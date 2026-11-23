"""Parity: GET /api/coin-icons/{symbol} served by Rust.

Both backends share one disk cache (<repo>/backend/coin_icons_cache), so a
scenario's first call (Python) may write the file the Rust call then reads.
The sandbox blocks outbound network for both, so a miss always takes the
letter-fallback path; PNG hits are seeded straight onto disk. Cache hits are
Starlette FileResponses: besides the compared headers, ETag, Last-Modified
and Accept-Ranges must match too (same file, same mtime).
The fetch path itself (200 -> PNG cached, redirects, size guard, write
failures) is pinned by recorded-transport tests in
backend-rs/src/routes/coin_icons.rs.
"""

import contextlib
import hashlib
import shutil
import tempfile
from pathlib import Path

import pytest

from conftest import ROOT

ROUTE = "GET /api/coin-icons/{symbol}"
CACHE = ROOT / "backend" / "coin_icons_cache"
# content-length is framing: the full Python app (middleware stack) streams a
# FileResponse chunked, Rust sends the length; bodies are compared byte for byte.
FILE_HEADERS = ("etag", "last-modified", "accept-ranges")
PNG = b"\x89PNG\r\n\x1a\nparity-fake-icon"


def dir_digest(path: Path) -> dict:
    """{relative path: sha256} for every file under ``path`` (empty if missing)."""
    if not path.exists():
        return {}
    return {
        str(p.relative_to(path)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(path.rglob("*"))
        if p.is_file()
    }


@contextlib.contextmanager
def isolated_dir(path: Path):
    """Run against an EMPTY ``path``: existing contents (in this repo 213 icon
    files are TRACKED in git) are moved aside, never deleted, and put back in
    the finally block - also when the body fails. Anything the body created is
    removed first, so the directory ends exactly as it began."""
    path.mkdir(exist_ok=True)
    aside = Path(tempfile.mkdtemp(prefix="coin-icons-aside-"))
    moved = []
    try:
        for entry in list(path.iterdir()):
            shutil.move(str(entry), str(aside / entry.name))
            moved.append(entry.name)
        yield path
    finally:
        for entry in list(path.iterdir()):
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry)
            else:
                entry.unlink()
        for name in moved:
            shutil.move(str(aside / name), str(path / name))
        shutil.rmtree(aside, ignore_errors=True)


@pytest.fixture(scope="module", autouse=True)
def real_cache_untouched():
    """Guard: the real cache directory must be byte-identical after this file."""
    before = dir_digest(CACHE)
    yield
    assert dir_digest(CACHE) == before, "parity run changed the real coin icon cache"


@pytest.fixture(autouse=True)
def clean_cache():
    with isolated_dir(CACHE):
        yield


def test_isolated_dir_restores_originals_and_removes_new_files(tmp_path):
    d = tmp_path / "cache"
    d.mkdir()
    (d / "keep.png").write_bytes(b"tracked-bytes")
    (d / "sub").mkdir()
    (d / "sub" / "nested.svg").write_bytes(b"nested")
    before = dir_digest(d)
    with isolated_dir(d):
        assert list(d.iterdir()) == []
        (d / "new.svg").write_bytes(b"created by a test")
    assert dir_digest(d) == before


def test_isolated_dir_restores_when_the_body_fails(tmp_path):
    d = tmp_path / "cache"
    d.mkdir()
    (d / "keep.png").write_bytes(b"tracked-bytes")
    before = dir_digest(d)
    with pytest.raises(RuntimeError):
        with isolated_dir(d):
            (d / "new.png").write_bytes(b"x")
            raise RuntimeError("test failed")
    assert dir_digest(d) == before


def assert_file_headers_same(result):
    for h in FILE_HEADERS:
        assert result.rs.headers.get(h) == result.py.headers.get(h), (
            f"header {h}: python={result.py.headers.get(h)!r} rust={result.rs.headers.get(h)!r}"
        )


@pytest.mark.covers(ROUTE)
def test_miss_falls_back_to_letter_svg(pair):
    # Python writes btc.svg; Rust then serves it as a file hit.
    r = pair.call("GET", "/api/coin-icons/BTC").assert_same()
    assert r.py.headers["content-type"] == "image/svg+xml"
    assert r.py.headers["cache-control"] == "public, max-age=86400"
    assert (CACHE / "btc.svg").is_file()


@pytest.mark.covers(ROUTE)
def test_cached_svg_hit_has_identical_file_headers(pair):
    pair.call("GET", "/api/coin-icons/eth")  # miss: Python writes eth.svg
    r = pair.call("GET", "/api/coin-icons/ETH").assert_same()
    assert_file_headers_same(r)
    assert "etag" in r.py.headers


@pytest.mark.covers(ROUTE)
def test_cached_png_hit_and_png_wins_over_svg(pair):
    (CACHE / "sol.png").write_bytes(PNG)
    (CACHE / "sol.svg").write_bytes(b"<svg/>")
    r = pair.call("GET", "/api/coin-icons/SOL").assert_same()
    assert r.py.headers["content-type"] == "image/png"
    assert r.py.body == PNG
    assert_file_headers_same(r)


@pytest.mark.covers(ROUTE)
def test_trailing_newline_symbol_matches_python_regex_dollar(pair):
    (CACHE / "ada.png").write_bytes(PNG)
    r = pair.call("GET", "/api/coin-icons/ADA%0A").assert_same()
    assert r.py.status == 200 and r.py.body == PNG


@pytest.mark.covers(ROUTE)
@pytest.mark.parametrize("raw", ["b..c", "%20ab", "ab%20", "%C3%A9", "%FF", "a%5Cb", "%0A", "ab%0A%0A", "a%00b", "a%2Ee"])
def test_invalid_symbol_is_400(pair, raw):
    r = pair.call("GET", f"/api/coin-icons/{raw}").assert_same()
    assert r.py.status == 400
    assert list(CACHE.iterdir()) == []


@pytest.mark.covers(ROUTE)
@pytest.mark.parametrize("path", ["/api/coin-icons/a%2Fb", "/api/coin-icons/a%2fb", "/api/coin-icons/%2E%2E%2Fetc"])
def test_encoded_slash_symbol_is_a_route_miss_never_a_file_read(pair, path):
    # Starlette decodes %2F before routing, so no icon route matches. The full
    # Python app then falls into its SPA catch-all (index.html, 200 - a quirk of
    # a built frontend, not icon behavior); Rust answers its plain 404. nginx
    # never sends such a path here, and neither backend touches the cache.
    r = pair.call("GET", path)
    assert r.rs.status == 404 and r.rs.json == {"detail": "Not Found"}
    assert r.py.status in (200, 404)
    assert list(CACHE.iterdir()) == []


@pytest.mark.covers(ROUTE)
@pytest.mark.parametrize("method", ["HEAD", "POST", "PUT", "DELETE"])
def test_other_methods_are_405(pair, method):
    (CACHE / "btc.png").write_bytes(PNG)
    r = pair.call(method, "/api/coin-icons/BTC").assert_same()
    assert r.py.status == 405


@pytest.mark.covers(ROUTE)
def test_overlong_symbol_is_500(pair):
    r = pair.call("GET", "/api/coin-icons/" + "a" * 300).assert_same()
    assert r.py.status == 500


@pytest.mark.covers(ROUTE)
def test_full_cache_serves_compact_svg_without_writing(pair):
    for i in range(5000):
        (CACHE / f"f{i}.png").write_bytes(b"")
    r = pair.call("GET", "/api/coin-icons/ZED").assert_same()
    assert r.py.status == 200 and b"\n" not in r.py.body
    assert not (CACHE / "zed.svg").exists()


@pytest.mark.covers(ROUTE)
@pytest.mark.parametrize(
    "rng,status",
    [
        ("bytes=0-5", 206),
        ("bytes=-4", 206),
        ("bytes=3-", 206),
        ("bytes=900-", 416),
        ("items=1-2", 400),
        ("bytes=abc", 400),
        ("bytes=5-2", 400),
        ("nonsense", 400),
    ],
)
def test_range_requests_match_starlette(pair, rng, status):
    (CACHE / "btc.png").write_bytes(PNG)
    r = pair.call("GET", "/api/coin-icons/BTC", headers={"Range": rng}).assert_same()
    assert r.py.status == status
    assert r.rs.headers.get("content-range") == r.py.headers.get("content-range")


@pytest.mark.covers(ROUTE)
def test_if_range_mismatch_serves_full_file(pair):
    (CACHE / "btc.png").write_bytes(PNG)
    r = pair.call("GET", "/api/coin-icons/BTC", headers={"Range": "bytes=0-3", "If-Range": '"nope"'}).assert_same()
    assert r.py.status == 200 and r.py.body == PNG
