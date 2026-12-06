"""Vector DB (WP 6E): ChromaDB collections for listings, news and seller messages, searched with citations.

    sync(names=None)                    -> {collection: rows added}   index the rows not indexed yet (idempotent)
    search(collection, query, k, where) -> list[Hit]                  best first; Hit.id is the source id
    query_vectors(collection, texts)    -> {row id: embedding}        many queries at once (8D–E, R69)
    listing_text(lead)                  -> str                        the guard-cleaned text a listing is indexed by
    status()                            -> dict                       backend, embedding and counts (CLI, pages)
    register_cli(app)                   `flask --app alphadesk index [--rebuild]`

Collections (one row per database row; the source id is the Chroma id and every agent cites it):
    listings   lead:<Lead.id>        guard-cleaned title + key attributes
                                     metadata: asset_type, currency, price, flags, flagged, untrusted
    news       news:<NewsItem.id>    guard-cleaned headline; metadata: asset, date, ts, source, flags, flagged
    messages   message:<Message.id>  delivered seller messages, ONLY the guard-cleaned text (never the raw body)
                                     metadata: deal_id, contact_id, flags, flagged

Privilege (AGENTS.md rule 8): only `agents/reader.py` may search `messages`. search() looks at the module that
called it and raises VectorAccessError (logged) for anyone else. This guards against mistakes in our own code;
it is not a sandbox.

Untrusted text (rule 7): everything is indexed as guard.scan()'s cleaned text, with the guard's flags in the
metadata. `flagged` = any guard flag; `untrusted` = scam or injection (the Appraiser's rule). Callers filter on
them and re-check the database row.

Embeddings (decision 6 Dec 2026):
    minilm   Chroma's built-in all-MiniLM-L6-v2 (ONNX, ~80 MB downloaded once into ~/.cache/chroma, no PyTorch)
    hash     offline: hashed words, word pairs and character trigrams (384 dims). Used in mock mode, in tests,
             and whenever the model can't load. Never downloads anything.
  Each embedding has its own collections (e.g. `listings_hash`), so switching never mixes vectors.

Store: persistent under instance/chroma (git-ignored), or in memory when TESTING. Settings (env or app.config):
    ALPHADESK_VECTORS=0              switch the vector DB off (agents then work exactly as before 6E)
    ALPHADESK_VECTOR_STORE           persistent | memory   (default: memory in tests, else persistent)
    ALPHADESK_VECTOR_DIR             folder of the persistent store (default: instance/chroma)
    ALPHADESK_EMBEDDINGS             minilm | hash  (default: hash in mock mode, else minilm)
Nothing here ever raises into an agent: a broken or missing store logs once and search() returns [].
"""
import logging
import math
import os
import re
import sys
import uuid
import zlib
from dataclasses import dataclass, field

from flask import current_app, has_app_context

AGENT = "vectors"
COLLECTIONS = ("listings", "news", "messages")
PREFIX = {"listings": "lead", "news": "news", "messages": "message"}
MESSAGE_READERS = {"alphadesk.agents.reader"}  # the only modules allowed to search seller messages
UNTRUSTED_FLAGS = {"scam", "injection"}
HASH_DIM = 384
BATCH = 256
# Lead attributes that describe the item (indexed with the title). Prices are metadata, not text.
LISTING_ATTRS = ("brand", "make", "model", "specs", "year", "trim", "condition", "category", "reference",
                 "area", "property_type", "bedrooms", "furnished", "license")
EXT_KEY = "alphadesk_vectors"

_log = logging.getLogger(__name__)


class VectorAccessError(PermissionError):
    """A module other than the Reader tried to search seller messages."""


@dataclass
class Hit:
    id: str  # source id, e.g. "lead:12" (cite this)
    collection: str
    row_id: int
    score: float  # cosine similarity, 1 = same meaning
    text: str  # guard-cleaned text that was indexed
    metadata: dict = field(default_factory=dict)


# ---------- settings ----------

def _setting(config_key: str, env_key: str, default: str = "") -> str:
    if has_app_context() and current_app.config.get(config_key) is not None:
        return str(current_app.config[config_key])
    return os.getenv(env_key, "") or default


def _mock() -> bool:
    if has_app_context():
        return bool(current_app.config.get("MOCK", True))
    return os.getenv("ALPHADESK_MOCK", "1") == "1"


def settings() -> dict:
    testing = has_app_context() and current_app.testing
    default_dir = os.path.join(current_app.instance_path, "chroma") if has_app_context() else "instance/chroma"
    embedding = _setting("EMBEDDINGS", "ALPHADESK_EMBEDDINGS").lower() or ("hash" if _mock() else "minilm")
    return {
        "enabled": _setting("VECTORS", "ALPHADESK_VECTORS", "1") not in ("0", "False", "false", "off"),
        "store": _setting("VECTOR_STORE", "ALPHADESK_VECTOR_STORE").lower() or ("memory" if testing else "persistent"),
        "dir": _setting("VECTOR_DIR", "ALPHADESK_VECTOR_DIR") or default_dir,
        "embedding": "hash" if _mock() else embedding,  # mock mode never downloads a model
    }


# ---------- embeddings ----------

class HashEmbedding:
    """Offline embedding: feature hashing of words, word pairs and character trigrams, L2-normalised.
    Deterministic across runs (crc32, not Python's salted hash())."""

    name = "hash"
    label = "offline hashed n-grams (no download)"

    def __call__(self, texts: list[str]) -> list[list[float]]:
        return [self._one(t) for t in texts]

    @staticmethod
    def _features(text: str):
        words = re.findall(r"[a-z0-9]+", (text or "").lower())
        for w in words:
            yield w, 1.0
            padded = f"#{w}#"
            for i in range(len(padded) - 2):
                yield "3:" + padded[i:i + 3], 0.5
        for a, b in zip(words, words[1:]):
            yield f"2:{a} {b}", 0.7

    def _one(self, text: str) -> list[float]:
        v = [0.0] * HASH_DIM
        for feature, weight in self._features(text):
            v[zlib.crc32(feature.encode("utf-8")) % HASH_DIM] += weight
        norm = math.sqrt(sum(x * x for x in v))
        if not norm:
            v[0], norm = 1.0, 1.0  # empty text: a fixed vector instead of zeros (cosine needs a length)
        return [x / norm for x in v]


class MiniLMEmbedding:
    """Chroma's built-in all-MiniLM-L6-v2 (ONNX). The first use downloads the model (~80 MB) and caches it."""

    name = "minilm"
    label = "all-MiniLM-L6-v2 (ONNX, Chroma default)"

    def __init__(self):
        from chromadb.utils.embedding_functions import DefaultEmbeddingFunction

        self._fn = DefaultEmbeddingFunction()
        self._fn(["warm up"])  # loads (and on the first run downloads) the model now, so failures show here

    def __call__(self, texts: list[str]) -> list[list[float]]:
        return [[float(x) for x in vec] for vec in self._fn(list(texts))]


def _embedding(name: str):
    if name == "minilm":
        try:
            return MiniLMEmbedding(), None
        except Exception as exc:  # no internet on the first run, broken onnxruntime, …
            return HashEmbedding(), f"MiniLM model unavailable ({type(exc).__name__}: {str(exc)[:120]}), using hashed n-grams"
    return HashEmbedding(), None


# ---------- the store ----------

class Store:
    def __init__(self, client, embed, kind: str, where: str, namespace: str = ""):
        self.client, self.embed, self.kind, self.where, self.namespace = client, embed, kind, where, namespace
        self._collections = {}

    def collection_name(self, name: str) -> str:
        return f"{self.namespace}{name}_{self.embed.name}"

    def collection(self, name: str):
        if name not in self._collections:
            self._collections[name] = self.client.get_or_create_collection(
                self.collection_name(name), metadata={"hnsw:space": "cosine"}, embedding_function=None)
        return self._collections[name]

    def drop(self, name: str) -> None:
        self._collections.pop(name, None)
        try:
            self.client.delete_collection(self.collection_name(name))
        except Exception:
            pass  # didn't exist


def get_store() -> Store | None:
    """The app's vector store, created on first use. None when switched off, chromadb is missing or broken."""
    if not has_app_context():
        return None
    ext = current_app.extensions
    if EXT_KEY in ext:
        return ext[EXT_KEY]
    cfg = settings()
    store, note = None, None
    if not cfg["enabled"]:
        note = "Vector DB switched off (ALPHADESK_VECTORS=0): agents use the knowledge graph only"
    else:
        try:
            import chromadb
            from chromadb.config import Settings as ChromaSettings

            chroma_settings = ChromaSettings(anonymized_telemetry=False)  # no network calls
            if cfg["store"] == "memory":
                # In-memory clients share one database per process, so each app gets its own namespace.
                client, where, namespace = chromadb.EphemeralClient(settings=chroma_settings), "memory", \
                    f"t{uuid.uuid4().hex[:10]}_"
            else:
                os.makedirs(cfg["dir"], exist_ok=True)
                client, where, namespace = chromadb.PersistentClient(path=cfg["dir"], settings=chroma_settings), \
                    cfg["dir"], ""
            embed, fallback = _embedding(cfg["embedding"])
            store = Store(client, embed, cfg["store"], where, namespace)
            note = (f"Vector DB ready: ChromaDB ({'in memory' if cfg['store'] == 'memory' else where}), "
                    f"embedding: {embed.label}{' (mock mode)' if _mock() else ''}")
            if fallback:
                note += f". ⚠ {fallback}"
        except ImportError:
            note = "chromadb is not installed (pip install -r requirements.txt): agents use the knowledge graph only"
        except Exception as exc:
            note = f"⚠ Vector DB unavailable ({type(exc).__name__}: {str(exc)[:160]}): knowledge graph only"
    ext[EXT_KEY] = store
    _note(note, embedding=store.embed.name if store else None, store=store.kind if store else None)
    return store


def _note(message: str, **data) -> None:
    _log.info(message)
    try:
        from .models import log

        log(AGENT, message, **data)
    except RuntimeError:
        pass


def reset_store() -> None:
    """Forget the app's store (the next call builds it again from the settings). For tests and the CLI."""
    if has_app_context():
        current_app.extensions.pop(EXT_KEY, None)


# ---------- what gets indexed ----------

def source_id(collection: str, row_id: int) -> str:
    return f"{PREFIX[collection]}:{row_id}"


def parse_source_id(sid: str) -> tuple[str, int]:
    kind, _, num = str(sid).partition(":")
    return kind, int(num)


def _scan(text: str):
    from . import guard

    return guard.scan(text)


def _flag_meta(flags) -> dict:
    flags = list(dict.fromkeys(flags or []))
    return {"flags": ",".join(flags), "flagged": bool(flags), "untrusted": bool(set(flags) & UNTRUSTED_FLAGS)}


def _listing_raw(lead) -> str:
    attrs = lead.attributes or {}
    parts = [lead.title or ""] + [f"{k.replace('_', ' ')}: {attrs[k]}" for k in LISTING_ATTRS
                                  if attrs.get(k) not in (None, "", [])]
    return " | ".join(str(p) for p in parts)


def listing_text(lead) -> str:
    """Title plus the attributes that describe the item, guard-cleaned (titles and attributes are untrusted)."""
    return _scan(_listing_raw(lead)).cleaned_text


def _listing_row(lead):
    result = _scan(_listing_raw(lead))
    flags = list((lead.attributes or {}).get("guard_flags") or []) + list(result.flags)
    meta = {"asset_type": lead.asset_type, "currency": lead.currency or "USD",
            "price": float(lead.asking_price or 0), **_flag_meta(flags)}
    return result.cleaned_text, meta


def _news_row(item):
    result = _scan(item.title)
    when = item.published_at
    meta = {"asset": item.asset or "", "source": item.source or "",
            "date": when.strftime("%Y-%m-%d") if when else "", "ts": int(when.timestamp()) if when else 0,
            **_flag_meta(list(item.guard_flags or []) + list(result.flags))}
    return result.cleaned_text, meta


def _message_row(message):
    result = _scan(message.body)  # only the cleaned text is stored; the raw body never enters the index
    flags = list(message.guard_flags or []) + list(result.flags) + ([] if result.allowed else ["blocked"])
    meta = {"deal_id": message.deal_id or 0, "contact_id": message.contact_id or 0, **_flag_meta(flags)}
    return result.cleaned_text, meta


def _source(name: str):
    """(query of the rows to index, row -> (text, metadata))."""
    from .market_data import NewsItem
    from .models import Lead, Message

    if name == "listings":
        return Lead.query, Lead, _listing_row
    if name == "news":
        return NewsItem.query, NewsItem, _news_row
    if name == "messages":
        return Message.query.filter_by(direction="in", status="sent"), Message, _message_row
    raise ValueError(f"unknown collection {name!r}; use one of {', '.join(COLLECTIONS)}")


# ---------- sync ----------

def sync(names=None) -> dict:
    """Index every row of the given collections (default: all) that isn't indexed yet. Idempotent; returns
    {collection: rows added}. Never raises: a failure is logged and that collection is skipped."""
    names = [names] if isinstance(names, str) else list(names or COLLECTIONS)
    store = get_store()
    if store is None:
        return {}
    added = {}
    for name in names:
        try:
            query, model, row = _source(name)
            col = store.collection(name)
            have = set(col.get(include=[])["ids"])
            todo = [rid for (rid,) in query.with_entities(model.id).order_by(model.id)
                    if source_id(name, rid) not in have]
            count = 0
            for start in range(0, len(todo), BATCH):
                rows = model.query.filter(model.id.in_(todo[start:start + BATCH])).all()
                ids, docs, metas = [], [], []
                for r in rows:
                    text, meta = row(r)
                    ids.append(source_id(name, r.id))
                    docs.append(text or "")
                    metas.append(meta)
                if ids:
                    col.upsert(ids=ids, documents=docs, metadatas=metas, embeddings=store.embed(docs))
                    count += len(ids)
            added[name] = count
        except Exception as exc:
            _note(f"⚠ Vector index of {name} failed: {type(exc).__name__}: {str(exc)[:200]}", collection=name)
            added[name] = 0
    if any(added.values()):
        _note("Vector DB indexed " + ", ".join(f"{n} {name}" for name, n in added.items() if n),
              added=added, embedding=store.embed.name)
    return added


# ---------- search ----------

def _caller_module(depth: int = 2) -> str:
    return sys._getframe(depth).f_globals.get("__name__", "")


def _where(where: dict | None):
    if not where:
        return None
    if len(where) == 1 or any(k.startswith("$") for k in where):
        return where
    return {"$and": [{k: v} for k, v in where.items()]}


def search(collection: str, query: str, k: int = 5, where: dict | None = None,
           embedding: list[float] | None = None) -> list[Hit]:
    """The k rows most similar to `query`, best first, as Hits with their source ids and scores.
    `where` filters on metadata, e.g. {"asset_type": "electronics", "untrusted": False}.
    `embedding`: the query's vector if the caller already has it (from query_vectors), so it isn't embedded again.
    Seller messages: only the Reader may search them (VectorAccessError otherwise)."""
    if collection not in COLLECTIONS:
        raise ValueError(f"unknown collection {collection!r}; use one of {', '.join(COLLECTIONS)}")
    if collection == "messages":
        caller = _caller_module()
        if caller not in MESSAGE_READERS:
            _note(f"⚠ Refused: {caller or 'unknown code'} tried to search seller messages (only the Reader may)",
                  flags=["privilege"], caller=caller)
            raise VectorAccessError(f"only the Reader may search seller messages, not {caller or 'unknown code'}")
    store = get_store()
    if store is None or not (query or "").strip() or k <= 0:
        return []
    try:
        col = store.collection(collection)
        total = col.count()
        if not total:
            return []
        vector = [float(x) for x in embedding] if embedding is not None else store.embed([query])[0]
        res = col.query(query_embeddings=[vector], n_results=min(k, total), where=_where(where),
                        include=["documents", "metadatas", "distances"])
    except Exception as exc:
        _note(f"⚠ Vector search in {collection} failed: {type(exc).__name__}: {str(exc)[:200]}", collection=collection)
        return []
    hits = []
    for sid, doc, meta, dist in zip(res["ids"][0], res["documents"][0], res["metadatas"][0], res["distances"][0]):
        hits.append(Hit(id=sid, collection=collection, row_id=parse_source_id(sid)[1],
                        score=round(1.0 - float(dist), 4), text=doc or "", metadata=dict(meta or {})))
    return hits


def query_vectors(collection: str, texts: dict[int, str]) -> dict[int, list[float]]:
    """Query vectors for many rows at once, {row id: query text} -> {row id: embedding} (WP 8D–E, R69).

    A row already indexed with exactly this text reuses its stored embedding; the others are embedded together
    in batches. Embedding the Appraiser's 112 scan queries one by one with MiniLM took about 40 s; this makes
    it one lookup. The vectors are the same ones search() would make, so the results don't change.
    {} when the vector DB is off or fails (callers then embed one by one, as before). Not for seller messages."""
    if collection not in COLLECTIONS or collection == "messages":
        raise ValueError(f"query_vectors works on listings and news, not {collection!r}")
    store = get_store()
    texts = {rid: text for rid, text in texts.items() if (text or "").strip()}
    if store is None or not texts:
        return {}
    out: dict[int, list[float]] = {}
    try:
        got = store.collection(collection).get(ids=[source_id(collection, rid) for rid in texts],
                                               include=["documents", "embeddings"])
        stored = got.get("embeddings")
        for i, sid in enumerate(got.get("ids") or []):
            rid = parse_source_id(sid)[1]
            vector = stored[i] if stored is not None else None
            if vector is not None and (got["documents"][i] or "") == texts.get(rid):
                out[rid] = [float(x) for x in vector]
        missing = [rid for rid in texts if rid not in out]
        for start in range(0, len(missing), BATCH):
            chunk = missing[start:start + BATCH]
            out.update(zip(chunk, store.embed([texts[rid] for rid in chunk])))
    except Exception as exc:
        _note(f"⚠ Vector query batch in {collection} failed: {type(exc).__name__}: {str(exc)[:200]}",
              collection=collection)
        return {}
    return out


def status() -> dict:
    store = get_store()
    if store is None:
        return {"enabled": False, "settings": settings()}
    counts = {}
    for name in COLLECTIONS:
        try:
            counts[name] = store.collection(name).count()
        except Exception:
            counts[name] = None
    return {"enabled": True, "store": store.kind, "where": store.where, "embedding": store.embed.name,
            "embedding_label": store.embed.label, "counts": counts}


# ---------- CLI ----------

def register_cli(app) -> None:
    import click

    @app.cli.command("index")
    @click.option("--rebuild", is_flag=True, help="Drop the collections first and index everything again.")
    def index_command(rebuild):
        """Index listings, news and seller messages into the vector DB (only rows not indexed yet)."""
        from .models import db

        store = get_store()
        if store is None:
            db.session.commit()
            print("Vector DB not available (see the log): nothing indexed.")
            return
        if rebuild:
            for name in COLLECTIONS:
                store.drop(name)
        added = sync()
        db.session.commit()
        s = status()
        print(f"Embedding: {s['embedding_label']} · store: {s['where']}")
        for name in COLLECTIONS:
            print(f"  {name:9} +{added.get(name, 0):<4} total {s['counts'][name]}")
