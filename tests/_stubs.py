"""Minimal stdlib stubs for optional runtime dependencies so unit tests and
--fixture eval run cleanly on dev-workspace without pip packages installed.
Real installed packages are always preferred when present."""
import math
import sys
import types
from collections import Counter


class _SimpleBM25Okapi:
    """Pure-Python BM25Okapi matching rank_bm25 semantics for unit tests."""

    def __init__(self, corpus, k1=1.5, b=0.75, epsilon=0.25):
        self.corpus_size = len(corpus)
        self.k1 = k1
        self.b = b
        self.doc_freqs = []
        self.doc_len = []
        df = Counter()
        total_len = 0
        for doc in corpus:
            self.doc_len.append(len(doc))
            total_len += len(doc)
            freqs = Counter(doc)
            self.doc_freqs.append(freqs)
            for word in freqs:
                df[word] += 1
        self.avgdl = (total_len / self.corpus_size) if self.corpus_size else 1.0
        self.idf = {}
        neg_idfs = []
        for word, freq in df.items():
            idf = math.log(self.corpus_size - freq + 0.5) - math.log(freq + 0.5)
            self.idf[word] = idf
            if idf < 0:
                neg_idfs.append(word)
        avg_idf = (sum(self.idf.values()) / len(self.idf)) if self.idf else 0.0
        eps = epsilon * avg_idf
        for word in neg_idfs:
            self.idf[word] = eps

    def get_scores(self, query):
        scores = [0.0] * self.corpus_size
        for q in query:
            idf = self.idf.get(q)
            if idf is None:
                continue
            for i, freqs in enumerate(self.doc_freqs):
                f = freqs.get(q, 0)
                if not f:
                    continue
                dl = self.doc_len[i]
                denom = f + self.k1 * (1.0 - self.b + self.b * dl / self.avgdl)
                scores[i] += idf * (f * (self.k1 + 1.0) / denom)
        return scores


class _FakeArray:
    """Tiny 1D/2D array stand-in supporting just the ops used in semantic_index."""

    def __init__(self, data, dtype=None):
        self.dtype = dtype
        if isinstance(data, _FakeArray):
            self.data = [row[:] if isinstance(row, list) else row for row in data.data]
        else:
            self.data = list(data)
        self.ndim = 2 if (self.data and isinstance(self.data[0], (list, tuple))) else 1

    def __len__(self):
        return len(self.data)

    def __iter__(self):
        return iter(self.data)

    def __getitem__(self, idx):
        if isinstance(idx, slice):
            return _FakeArray(self.data[idx], dtype=self.dtype)
        if isinstance(idx, _FakeArray):
            return _FakeArray([self.data[i] for i in idx.data])
        if isinstance(idx, list):
            return _FakeArray([self.data[i] for i in idx])
        return self.data[idx]

    def __setitem__(self, idx, val):
        if isinstance(idx, _FakeArray):
            if self.ndim == 2:
                for i, row in enumerate(self.data):
                    mask_row = idx.data[i]
                    for j in range(len(row)):
                        if mask_row[j]:
                            row[j] = val
            else:
                for i, m in enumerate(idx.data):
                    if m:
                        self.data[i] = val
        else:
            self.data[idx] = val

    def __eq__(self, other):
        if self.ndim == 2:
            return _FakeArray([[v == other for v in row] for row in self.data])
        return _FakeArray([v == other for v in self.data])

    def __neg__(self):
        if self.ndim == 2:
            return _FakeArray([[-v for v in row] for row in self.data])
        return _FakeArray([-v for v in self.data])

    def __matmul__(self, other):
        ov = other.data if isinstance(other, _FakeArray) else list(other)
        if self.ndim == 2:
            return _FakeArray([sum(a * b for a, b in zip(row, ov)) for row in self.data])
        return sum(a * b for a, b in zip(self.data, ov))

    def __truediv__(self, other):
        if self.ndim == 2 and isinstance(other, _FakeArray):
            out = []
            for row, drow in zip(self.data, other.data):
                d = drow[0] if isinstance(drow, list) else drow
                out.append([v / d for v in row])
            return _FakeArray(out)
        d = float(other)
        return _FakeArray([v / d for v in self.data])

    def any(self):
        return any(bool(x) for x in self.data)

    def sum(self):
        return sum(1 if isinstance(x, bool) and x else (x if not isinstance(x, bool) else 0) for x in self.data)


def _install_fake_numpy():
    np_mod = types.ModuleType("numpy")
    np_mod.float32 = float
    np_mod.inf = float("inf")
    np_mod.array = lambda data, dtype=None: _FakeArray(data, dtype=dtype)
    np_mod.where = lambda cond, a, b: _FakeArray([
        av if cv else b for cv, av in zip(cond.data, a.data)
    ])
    np_mod.argpartition = lambda arr, kth: _FakeArray(
        sorted(range(len(arr.data)), key=lambda i: arr.data[i])
    )
    np_mod.argsort = lambda arr: _FakeArray(
        sorted(range(len(arr.data)), key=lambda i: arr.data[i])
    )

    linalg = types.ModuleType("numpy.linalg")

    def _norm(arr, axis=None, keepdims=False):
        if axis == 1:
            vals = [math.sqrt(sum(v * v for v in row)) for row in arr.data]
            return _FakeArray([[v] for v in vals] if keepdims else vals)
        return math.sqrt(sum(v * v for v in arr.data))

    linalg.norm = _norm
    np_mod.linalg = linalg
    sys.modules["numpy"] = np_mod
    sys.modules["numpy.linalg"] = linalg


def install_stubs():
    """Install minimal stubs for any missing third-party packages."""
    try:
        import rank_bm25  # noqa: F401
    except ImportError:
        mod = types.ModuleType("rank_bm25")
        mod.BM25Okapi = _SimpleBM25Okapi
        sys.modules["rank_bm25"] = mod

    try:
        import numpy  # noqa: F401
    except ImportError:
        _install_fake_numpy()

    try:
        import openai  # noqa: F401
    except ImportError:
        mod = types.ModuleType("openai")

        class _DummyOpenAI:
            def __init__(self, *args, **kwargs):
                self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=None))
                self.embeddings = types.SimpleNamespace(create=None)

        mod.OpenAI = _DummyOpenAI
        sys.modules["openai"] = mod

    try:
        import flask  # noqa: F401
    except ImportError:
        mod = types.ModuleType("flask")

        class _DummyFlask:
            def __init__(self, *args, **kwargs):
                self.routes = {}

            def before_request(self, fn):
                return fn

            def after_request(self, fn):
                return fn

            def route(self, rule, **kwargs):
                def _dec(fn):
                    self.routes[rule] = fn
                    return fn
                return _dec

        mod.Flask = _DummyFlask
        mod.Response = lambda data, **kw: (data, kw)
        mod.jsonify = lambda obj: obj
        mod.request = types.SimpleNamespace(args={}, method="GET", get_json=lambda **kw: {})
        mod.send_from_directory = lambda *a, **kw: None
        sys.modules["flask"] = mod
