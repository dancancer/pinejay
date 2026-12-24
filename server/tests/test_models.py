import hashlib
import http.server
import threading

import pytest

from pinejay import models, words

BODY = bytes(range(256)) * 4000


@pytest.fixture
def site():
    """一个支持续传的下载站；cut 不为 0 时传到一半就断。"""
    class Handler(http.server.BaseHTTPRequestHandler):
        cut, asked = 0, []

        def do_GET(self):
            start = int((self.headers.get("Range") or "bytes=0-")[6:-1])
            Handler.asked.append(start)
            if start >= len(BODY):
                self.send_error(416)
                return
            self.send_response(206 if start else 200)
            self.send_header("Content-Length", str(len(BODY) - start))
            self.end_headers()
            self.wfile.write(BODY[start:Handler.cut or None])

        def log_message(self, *_):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    Handler.url = f"http://127.0.0.1:{server.server_port}/{{name}}"
    yield Handler
    server.shutdown()


FILE = models.ModelFile("r", "v", "p", "m.onnx", hashlib.sha256(BODY).hexdigest())


def test_a_broken_download_continues_where_it_stopped(cfg, site, monkeypatch):
    monkeypatch.setenv("PINEJAY_MODEL_URL", site.url)
    site.cut = 600_000
    with pytest.raises(models.ModelMissing):
        models.fetch(cfg, [FILE])
    assert not models.present(cfg, [FILE])
    site.cut = 0
    path, = models.fetch(cfg, [FILE])
    assert path.read_bytes() == BODY and site.asked[0] == 0 and site.asked[-1] > 0
    asked = len(site.asked)
    assert models.fetch(cfg, [FILE]) == [path] and len(site.asked) == asked  # 有了就不再下载


def test_stopping_does_not_wait_for_the_download(cfg, site, monkeypatch):
    monkeypatch.setenv("PINEJAY_MODEL_URL", site.url)
    with pytest.raises(models.ModelMissing, match="接着下"):
        models.fetch(cfg, [FILE], lambda: True)


def test_the_mirror_is_used_when_the_first_site_fails(cfg, site, monkeypatch):
    monkeypatch.delenv("PINEJAY_MODEL_URL", raising=False)
    monkeypatch.setattr(models, "SOURCES", ("http://127.0.0.1:1/{name}", site.url))
    assert models.fetch(cfg, [FILE])[0].read_bytes() == BODY


def test_words_are_cut_the_bert_way(tmp_path):
    vocab = tmp_path / "vocab.txt"
    vocab.write_text("\n".join(["[PAD]", "[UNK]", "[CLS]", "[SEP]", "\u2028", "猫", "窗", "cafe", "sun", "##set", ",", "2"]), encoding="utf-8", newline="\n")
    cut = lambda text: words.encode(text, vocab)
    assert cut("窗 猫") == cut("窗猫") == [2, 6, 5, 3]
    assert cut("Café,SUNSET") == [2, 7, 10, 8, 9, 3]
    assert cut("sunny 犬") == [2, 1, 1, 3]
    assert cut("") == [2, 3] and len(cut("猫" * 99)) == words.LIMIT
