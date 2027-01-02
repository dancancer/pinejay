"""按画面找图：换模型、用显卡、内存和下载。onnxruntime 是假的，不用真的模型。"""
import hashlib
import json
import shutil
import sys
import threading
import time
import types

import numpy as np
import pytest

from pinejay import embed, geo, models, onnxcut, preview, search, settings, trips
from pinejay.indexer import Context, Indexer
from pinejay.store import MAX_ATTEMPTS

from .conftest import make_photo

STANDARD, ACCURATE = embed.MODELS["standard"], embed.MODELS["accurate"]
SHOTS = 4
InvalidProtobuf = type("InvalidProtobuf", (Exception,), {})  # onnxruntime 读到坏文件时报的错


class FakeOrt(types.ModuleType):
    """两个模型给出的长短不同，混着用马上会报错；对同一张照片的打分正好相反，看得出结果是谁给的。"""

    def __init__(self):
        super().__init__("onnxruntime")
        self.available, self.opened, self.looked, self.broken, self.preloaded, self.card = ["CPUExecutionProvider"], [], [], lambda gpu, at: None, None, None
        self.SessionOptions = types.SimpleNamespace

    def get_available_providers(self):
        return self.available

    def preload_dlls(self, directory):
        self.preloaded = directory

    def InferenceSession(self, path, options, providers, enable_fallback):
        assert enable_fallback == 0
        gpu = any(p[0] == embed.CUDA[0] for p in providers)
        self.opened.append((path.name, "gpu" if gpu else "cpu"))
        self.fail(gpu, "open")
        if path.read_bytes() == b"bad":
            raise InvalidProtobuf("Protobuf parsing failed.")
        if gpu:
            self.card = providers[0][1]
            if self.preloaded != "":  # 空的表示从安装的包里找
                raise RuntimeError("Failed to load library libonnxruntime_providers_cuda.so: libcublasLt.so.12: cannot open shared object file")
        used = [embed.CUDA[0]] if gpu and self.broken(gpu, "providers") is None else []

        def run(outputs, inputs):
            accurate = path.name.startswith(ACCURATE.name)
            if outputs == ["text_embeds"]:
                return [np.eye(3 if accurate else 2, dtype=np.float32)[:1]]
            x = inputs["pixel_values"]
            self.fail(gpu, "blank" if (x == 1).all() else "photos")
            light = x.mean(axis=(1, 2, 3))
            self.looked += [(path.name, "gpu" if gpu else "cpu")] * (0 if (x == 1).all() else len(x))
            return [np.stack([-light, light * 0 + 1, light * 0], 1) if accurate else np.stack([light, light * 0 + 1], 1)]
        return types.SimpleNamespace(run=run, get_providers=lambda: [*used, "CPUExecutionProvider"])

    def fail(self, gpu, at):
        if problem := self.broken(gpu, at):
            raise RuntimeError(problem)


@pytest.fixture
def ort(monkeypatch):
    fake = FakeOrt()
    monkeypatch.setitem(sys.modules, "onnxruntime", fake)
    monkeypatch.setattr(embed, "installed", lambda: True)
    monkeypatch.setattr(embed, "common", lambda name: 0)
    monkeypatch.setattr(models, "_good", lambda path, digest: path.is_file())
    monkeypatch.setattr(embed, "_reader", None)
    return fake


@pytest.fixture
def lib(library, ort, monkeypatch):
    monkeypatch.setattr(preview, "run_large", lambda *_: 0)  # 这里只数看画面这一步做了几张
    for i in range(SHOTS):
        make_photo(library.root / f"{i}.jpg", seed=i, taken=f"2024-03-0{i + 1}T10:00:00")
    library.index()
    home = library.store.cfg.data_dir / "models"
    home.mkdir()
    (home / embed.VOCAB.name).write_text("[UNK]\n[CLS]\n[SEP]", encoding="utf-8", newline="\n")
    for model in embed.MODELS.values():
        for path in embed._halves(library.store.cfg, model).values():
            path.write_bytes(b"")
    settings.update(library.store, {"semantic_enabled": True})
    return library


TICK = 0.02  # Windows 的时钟约 16 毫秒才走一格；两轮挤在同一格里，后一轮会当成“本轮刚失败过”而跳过


def look(lib, limit=100, ctx=None) -> Context:
    """看照片直到看完；给了 limit 就只看那么多张。"""
    ctx = ctx or Context(lib.store, threading.Event())
    while embed.run(ctx, limit) and limit == 100:
        pass
    return ctx


def rows(lib) -> dict:
    return dict(lib.store.conn.execute("SELECT model, COUNT(*) FROM embeddings GROUP BY model").fetchall())


def choose(lib, name):
    settings.update(lib.store, {"semantic_model": name})


def test_searches_use_the_old_results_until_every_photo_is_seen_again(lib, client, ort):
    found = lambda **more: [p["id"] for p in client.get("/api/v1/photos", params={"semantic": "猫", "loose": "true", **more}).json()["photos"]]
    progress = lambda: Indexer(lib.store).status()["progress"]["embed"]
    look(lib)
    before = found()
    assert len(before) == SHOTS and rows(lib) == {STANDARD.name: SHOTS}
    choose(lib, "accurate")
    look(lib, 3)
    assert rows(lib) == {STANDARD.name: SHOTS, ACCURATE.name: 3}
    assert found() == before and len(client.get("/api/v1/photos", params={"similar_to": before[0]}).json()["photos"]) == SHOTS - 1
    assert (progress()["done"], progress()["total"]) == (3, SHOTS)  # 只数新模型看过的，不会超过总数
    look(lib)
    assert rows(lib) == {ACCURATE.name: SHOTS} and progress()["done"] == SHOTS
    assert found() == before[::-1] and len(client.get("/api/v1/photos", params={"similar_to": before[0]}).json()["photos"]) == SHOTS - 1
    assert [name for name, _ in ort.looked].count(ACCURATE.name + ".image.onnx") == SHOTS  # 中途重新开始，看过的不重看


def test_the_new_results_are_used_once_they_reach_as_many_photos(lib, ort):
    """刚开启就改成“更准确”的：原来那个只看了几张，不能一直只搜那几张。"""
    using = lambda: embed.usable(lib.store.cfg, lib.store.conn)
    ctx = look(lib, 2)
    choose(lib, "accurate")
    look(lib, 1, ctx)
    assert using() == STANDARD
    look(lib, 1, ctx)
    assert using() == ACCURATE and rows(lib) == {STANDARD.name: 2, ACCURATE.name: 2}
    choose(lib, "standard")  # 这时改回去，两份都接着用
    look(lib, 1, ctx)
    assert using() == STANDARD and rows(lib) == {STANDARD.name: 3, ACCURATE.name: 2}
    choose(lib, "accurate")
    look(lib, 100, ctx)
    assert using() == ACCURATE and rows(lib) == {ACCURATE.name: SHOTS}


def test_changing_back_half_way_costs_nothing(lib, ort):
    ctx = look(lib, 3)  # 还差一张没看完就换了
    choose(lib, "accurate")
    look(lib, 2, ctx)
    choose(lib, "standard")
    assert rows(lib) == {STANDARD.name: 3, ACCURATE.name: 2}
    ort.looked.clear()
    look(lib, 100, ctx)
    assert rows(lib) == {STANDARD.name: SHOTS, ACCURATE.name: 2} and [name for name, _ in ort.looked] == [STANDARD.name + ".image.onnx"]
    assert embed.usable(lib.store.cfg, lib.store.conn) == STANDARD
    choose(lib, "accurate")  # 再改过去，看过的两张不用重看
    ort.broken = lambda gpu, at: at == "photos" and choose(lib, "standard")  # 换主意的同时后台正好看完，也不能动原来的结果
    look(lib, 100, ctx)
    assert rows(lib) == {STANDARD.name: SHOTS, ACCURATE.name: SHOTS} and [name for name, _ in ort.looked[1:]] == [ACCURATE.name + ".image.onnx"] * 2
    assert embed.usable(lib.store.cfg, lib.store.conn) == STANDARD
    ort.broken = lambda gpu, at: None
    choose(lib, "accurate")
    look(lib, 100, ctx)
    assert rows(lib) == {ACCURATE.name: SHOTS}
    choose(lib, "standard")
    look(lib, 1, ctx)
    choose(lib, "accurate")
    look(lib, 100, ctx)
    assert rows(lib) == {STANDARD.name: 1, ACCURATE.name: SHOTS}  # 已经换完的，再反过来也一样


def test_results_are_usable_from_the_first_photo(lib, ort):
    """头一次用、或者原来那个模型的文件没了：不用等看完就能搜。"""
    using = lambda: embed.usable(lib.store.cfg, lib.store.conn)
    assert using() is None
    look(lib, 1)
    assert using() == STANDARD
    embed._halves(lib.store.cfg, STANDARD)["text_embeds"].unlink()
    assert using() is None
    choose(lib, "accurate")
    look(lib, 1)
    assert using() == ACCURATE


def test_photos_that_fail_do_not_block_the_change(lib):
    look(lib)
    choose(lib, "accurate")
    fps = [r[0] for r in lib.store.preview_conn.execute("SELECT DISTINCT fingerprint FROM previews ORDER BY fingerprint")]
    saved = {fp: [tuple(r) for r in lib.store.preview_conn.execute(
        "SELECT fingerprint, kind, mime, data, sha FROM previews WHERE fingerprint=?", (fp,))] for fp in fps}
    lib.store.preview_conn.execute("DELETE FROM previews")
    lib.store.preview_conn.commit()
    for _ in range(MAX_ATTEMPTS):
        time.sleep(TICK)
        look(lib)
    assert rows(lib) == {STANDARD.name: SHOTS} and embed.usable(lib.store.cfg, lib.store.conn) == STANDARD  # 一张都没看成，原来的结果不能丢
    lib.store.conn.execute("DELETE FROM errors")
    lib.store.preview_conn.executemany(
        "INSERT OR REPLACE INTO previews(fingerprint, kind, mime, data, sha) VALUES(?,?,?,?,?)",
        [row for fp in fps[1:] for row in saved[fp]])
    lib.store.preview_conn.commit()
    for _ in range(MAX_ATTEMPTS):  # 还会再试的不算看完，原来的结果这时还搜得到它
        assert rows(lib)[STANDARD.name] == SHOTS and embed.usable(lib.store.cfg, lib.store.conn) == STANDARD
        time.sleep(TICK)
        look(lib)
    assert rows(lib) == {ACCURATE.name: SHOTS - 1} and embed.usable(lib.store.cfg, lib.store.conn) == ACCURATE


@pytest.mark.parametrize("change", [{"semantic_model": "standard"}, {"semantic_enabled": False}, {"analysis_paused": True}])
def test_a_change_of_mind_stops_the_work_at_once(lib, ort, monkeypatch, change):
    """换回来、关掉或暂停：手上这一批看完就停，也不能占着后台下完 1.6 GB。"""
    monkeypatch.setattr(embed, "BATCH", 1)
    choose(lib, "accurate")
    ctx, asked = Context(lib.store, threading.Event()), []
    ort.broken = lambda gpu, at: at == "photos" and settings.update(lib.store, change) and None
    assert embed.run(ctx, 100) == 1
    settings.update(lib.store, {"semantic_enabled": True, "analysis_paused": False, "semantic_model": "accurate"})

    def files(cfg, model, stopped):
        asked.append(stopped())
        settings.update(lib.store, change)
        asked.append(stopped())
        raise models.ModelMissing("下次接着下")
    monkeypatch.setattr(embed, "files", files)
    ctx.looker = None
    with pytest.raises(models.ModelMissing):
        embed.run(ctx, 100)
    assert asked == [False, True]


def test_a_round_leaves_time_for_the_other_steps(lib, monkeypatch):
    monkeypatch.setattr(embed, "BATCH", 2)
    monkeypatch.setattr(embed, "ROUND", 0)
    assert embed.run(Context(lib.store, threading.Event()), 100) == 2


CARD = ["CUDAExecutionProvider", "CPUExecutionProvider"]


@pytest.mark.parametrize("choice, available, broken, device", [
    ("accurate", CARD, {}, ("gpu", None)),
    ("standard", CARD, {}, ("cpu", "standard_model")),
    ("accurate", CARD[1:], {}, ("cpu", "no_gpu_support")),
    ("accurate", CARD, {"providers": "没有载入"}, ("cpu", "no_usable_gpu")),
    ("accurate", CARD, {"open": "CUDA failure 100: no CUDA-capable device is detected"}, ("cpu", "no_usable_gpu")),
    ("accurate", CARD, {"blank": "no kernel image is available for execution on the device"}, ("cpu", "no_usable_gpu")),
    ("accurate", CARD, {"open": "CUDA failure 2: out of memory"}, ("cpu", "gpu_failed")),
    ("accurate", CARD, {"photos": "Failed to allocate memory for requested buffer"}, ("cpu", "gpu_failed"))])
def test_the_card_is_used_when_it_works_and_the_status_tells_the_truth(lib, ort, choice, available, broken, device):
    choose(lib, choice)
    ort.available, ort.broken = available, lambda gpu, at: broken.get(at) if gpu else None
    indexer = Indexer(lib.store)
    device_now = lambda: indexer.status()["insight"]["semantic_device"]
    assert device_now() is None  # 还没开始看，不猜
    look(lib, 100, Context(lib.store, threading.Event(), indexer._device))
    assert device_now() == dict(zip(("on", "reason"), device))
    assert rows(lib) == {embed.MODELS[choice].name: SHOTS}
    assert {on for _, on in ort.looked} == {device[0]} and len(ort.looked) == SHOTS
    assert lib.store.conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0  # 显卡出错不怪照片
    choose(lib, "standard" if choice == "accurate" else "accurate")
    assert device_now() is None


def test_the_card_gets_the_measured_limits(lib, ort):
    """少了哪一项都照样能跑，只是显存会越占越多。这些值和一次 16 张一起，在 6 万多张照片上量过。"""
    ort.available = CARD
    choose(lib, "accurate")
    look(lib, 1)
    assert ort.card == {"gpu_mem_limit": str(2560 * 1024 * 1024), "arena_extend_strategy": "kSameAsRequested", "cudnn_conv_algo_search": "HEURISTIC",
                        "cudnn_conv_use_max_workspace": "0", "use_ep_level_unified_stream": "1"} and embed.BATCH == 16


def test_the_background_thread_reports_what_it_runs_on(lib):
    indexer = Indexer(lib.store)
    indexer.start()
    try:
        until = time.monotonic() + 20
        while (status := indexer.status())["insight"]["semantic_device"] is None and time.monotonic() < until:
            time.sleep(0.05)
        assert status["insight"]["semantic_device"] == {"on": "cpu", "reason": "no_gpu_support"}
    finally:
        assert indexer.close(20)


def test_a_card_that_failed_is_tried_again_later(lib, ort, monkeypatch):
    choose(lib, "accurate")
    ort.available, ort.broken = CARD, lambda gpu, at: "out of memory" if gpu and at == "photos" else None
    ctx = look(lib, 1)
    ort.broken = lambda gpu, at: None
    look(lib, 1, ctx)
    assert [on for _, on in ort.looked] == ["cpu", "cpu"]  # 刚出过错，先不去试
    ctx.looker.retry_at = 0
    look(lib, 1, ctx)
    assert [on for _, on in ort.looked] == ["cpu", "cpu", "gpu"] and ctx.device["on"] == "gpu"


def test_memory_is_given_back_when_there_is_nothing_left_to_see(lib):
    ctx = look(lib, 1)
    assert ctx.looker is not None
    look(lib, 100, ctx)
    assert ctx.looker is None
    make_photo(lib.root / "new.jpg", seed=50)
    lib.index()
    look(lib, 1, ctx)
    settings.update(lib.store, {"semantic_enabled": False})
    assert ctx.looker is not None and Indexer(lib.store)._insight_round(ctx) == 0
    assert ctx.looker is None  # 关掉以后也不留着，写描述可能还要跑几天


def test_only_steps_that_change_places_or_words_refresh_the_library(lib, monkeypatch):
    refreshed = []
    for module, name in ((geo, "refresh"), (search, "refresh_texts"), (trips, "refresh")):
        monkeypatch.setattr(module, name, lambda *_: refreshed.append(1))
    ctx = Context(lib.store, threading.Event())
    assert Indexer(lib.store)._insight_round(ctx) == SHOTS and not refreshed
    settings.update(lib.store, {"people_enabled": True})
    monkeypatch.setattr("pinejay.people.run", lambda *_: 1)  # 认出的人名也能搜
    assert Indexer(lib.store)._insight_round(ctx) == 1 and len(refreshed) == 3
    settings.update(lib.store, {"people_enabled": False, "vision_enabled": True, "vision_base_url": "http://127.0.0.1:9/v1", "vision_model": "m"})
    monkeypatch.setattr("pinejay.vision.run", lambda *_: 1)
    assert Indexer(lib.store)._insight_round(ctx) == 1 and len(refreshed) == 6


def test_a_download_shows_how_far_it_is(lib, monkeypatch):
    indexer = Indexer(lib.store)
    shown = lambda: indexer.status()["insight"]["semantic_download"]
    choose(lib, "accurate")
    part = lib.store.cfg.data_dir / "models" / f"{ACCURATE.source.name}.part"
    part.write_bytes(bytes(100))
    assert shown() is None  # 停着的时候不说正在下载
    indexer._report("insight", stage="embed")
    assert shown() == {"done": 100, "total": ACCURATE.size}
    part.unlink()
    assert shown() is None
    monkeypatch.setattr(embed, "files", lambda *_: (_ for _ in ()).throw(models.ModelMissing("连接中断")))
    assert indexer._insight_round(Context(lib.store, threading.Event())) == 0
    problem = lambda: indexer.status()["insight"]["semantic_problem"]
    assert problem() is None  # 上次的问题，正在重试时不再说
    indexer._report("insight", stage=None)
    assert problem() == "连接中断"


@pytest.mark.parametrize("half", ["image_embeds", "text_embeds"])
def test_a_damaged_file_is_fetched_again_and_does_not_stop_the_other_steps(lib, client, ort, monkeypatch, half):
    ask = lambda: client.get("/api/v1/photos", params={"semantic": "猫"})
    path, indexer, later = embed._halves(lib.store.cfg, STANDARD)[half], Indexer(lib.store), []
    settings.update(lib.store, {"vision_enabled": True, "vision_base_url": "http://127.0.0.1:9/v1", "vision_model": "m"})
    monkeypatch.setattr("pinejay.vision.run", lambda *_: later.append("vision") or 0)
    monkeypatch.setattr("pinejay.geo.run", lambda *_: later.append("geo") or 0)
    step = lambda: indexer._insight_round(Context(lib.store, threading.Event()))
    if half == "text_embeds":
        look(lib)
        path.write_bytes(b"bad")
        assert ask().json()["error"]["details"] == {"reason": "preparing"}  # 不是报“服务端出错了”
    else:
        path.write_bytes(b"bad")
        assert step() == 0 and later == ["vision", "geo"] and "坏了" in indexer._problems["embed"]
    assert not path.exists()

    def split(source, halves):
        for p in halves.values():
            p.write_bytes(b"")
    monkeypatch.setattr(onnxcut, "split", split)
    monkeypatch.setattr(models, "_download", lambda url, part, stopped: part.write_bytes(b"x"))
    step()
    assert ask().status_code == 200 and rows(lib) == {STANDARD.name: SHOTS} and "embed" not in indexer._problems


def test_a_model_that_cannot_be_opened_is_kept_and_says_why(lib, ort):
    """内存不够之类的，不是文件的错，不能删掉重下。"""
    ort.broken = lambda gpu, at: "bad allocation" if at == "open" else None
    with pytest.raises(models.ModelMissing, match="bad allocation"):
        look(lib)
    assert embed.present(lib.store.cfg, STANDARD)


def test_only_one_model_is_kept_in_memory(lib, ort):
    """换模型时先放掉旧的再载入新的，免得同时占两份。"""
    cfg, conn, held = lib.store.cfg, lib.store.conn, []
    embed.reader(cfg, STANDARD)
    ort.broken = lambda gpu, at: held.append(embed._reader)
    assert embed.reader(cfg, ACCURATE).model == ACCURATE and held == [None]
    ort.broken = lambda gpu, at: None
    look(lib)
    index = embed.VectorIndex()
    index._load(conn, STANDARD.name)

    def execute(sql, *args):
        held.append(index._loaded)
        return conn.execute(sql, *args)
    index._load(types.SimpleNamespace(execute=execute), ACCURATE.name)
    assert held[-1] is None


def _field(number: int, body: bytes) -> bytes:
    return b"".join(onnxcut._pack(number, [body]))


def _model() -> tuple[bytes, bytes, bytes]:
    """一个小模型，以及它读字、看图的两半。"""
    node = lambda uses, makes: _field(1, b"".join(_field(1, x) for x in uses) + _field(2, makes))
    value = lambda number, name: _field(number, _field(1, name))
    tensor = lambda name: _field(5, _field(8, name) + _field(9, bytes(300)))  # 超过 127 字节，长度要占两个字节
    text = [node([b"ids"], b"t"), node([b"t", b"weight_t"], b"text_embeds"), tensor(b"weight_t"), value(11, b"ids"), value(12, b"text_embeds")]
    image = [node([b"pixels", b"weight_i"], b"image_embeds"), tensor(b"weight_i"), value(11, b"pixels"), value(12, b"image_embeds")]
    head = b"\x08\x08"  # 版本号之类的字段原样留下
    mixed = [x for pair in zip(text, image + [b""]) for x in pair]
    return tuple(head + _field(7, b"".join(x)) for x in (mixed, text, image))


def test_model_keeps_only_the_half_it_needs():
    whole, text, image = _model()
    assert b"".join(onnxcut.keep(whole, "text_embeds")) == text and b"".join(onnxcut.keep(whole, "image_embeds")) == image
    with pytest.raises(ValueError):
        onnxcut.keep(whole, "没有这一项")


def test_a_model_is_stored_as_two_halves_and_not_twice(cfg, monkeypatch):
    whole, text, image = _model()
    home = cfg.data_dir / "models"
    home.mkdir(parents=True)
    (home / embed.VOCAB.name).write_bytes(b"x")
    model = ACCURATE._replace(source=ACCURATE.source._replace(digest=hashlib.sha256(whole).hexdigest()))
    monkeypatch.setattr(embed, "VOCAB", embed.VOCAB._replace(digest=hashlib.sha256(b"x").hexdigest()))
    assert not embed.present(cfg, model)
    (home / model.source.name).write_bytes(whole)
    assert embed.present(cfg, model)
    split = onnxcut.split
    monkeypatch.setattr(onnxcut, "split", lambda *_: (_ for _ in ()).throw(OSError("硬盘满了")))
    with pytest.raises(models.ModelMissing, match="硬盘满了"):  # 说得出原因，也不耽误后面的步骤
        embed.files(cfg, model)
    monkeypatch.setattr(onnxcut, "split", split)
    for _ in range(2):  # 第二次不再需要原文件
        got = embed.files(cfg, model)
        assert got["image_embeds"].read_bytes() == image and got["text_embeds"].read_bytes() == text and embed.present(cfg, model)
        assert sorted(p.name for p in home.iterdir()) == sorted([embed.VOCAB.name, f"{model.name}.image.onnx", f"{model.name}.text.onnx"])


def test_a_half_is_never_left_unfinished(tmp_path, monkeypatch):
    """两半以后不再核对，所以确实写进硬盘了才能叫这个名字；没写完的不留着占地方。"""
    halves, asked = {f"{x}_embeds": tmp_path / f"{x}.onnx" for x in ("image", "text")}, []
    (tmp_path / "whole").write_bytes(_model()[0])

    def fsync(_):
        asked.append(any(p.exists() for p in halves.values()))
        raise OSError("硬盘满了")
    monkeypatch.setattr(onnxcut.os, "fsync", fsync)
    with pytest.raises(OSError):
        onnxcut.split(tmp_path / "whole", halves)
    assert asked == [False] and [p.name for p in tmp_path.iterdir()] == ["whole"]


def test_a_model_is_split_only_once_when_two_ask_together(lib, monkeypatch):
    for path in embed._halves(lib.store.cfg, STANDARD).values():
        path.unlink()
    (lib.store.cfg.data_dir / "models" / STANDARD.source.name).write_bytes(b"x")
    calls = []

    def split(source, halves):
        calls.append(source)
        time.sleep(0.2)
        for p in halves.values():
            p.write_bytes(b"")
    monkeypatch.setattr(onnxcut, "split", split)
    both = [threading.Thread(target=embed.files, args=(lib.store.cfg, STANDARD)) for _ in range(2)]
    for x in both:
        x.start()
    for x in both:
        x.join()
    assert len(calls) == 1


def test_a_model_that_does_not_fit_is_not_downloaded(lib, monkeypatch):
    """硬盘写满以后，星标和设置也存不进去。下载和拆开各要一份的地方，还得有富余。"""
    home, asked = lib.store.cfg.data_dir / "models", []
    for path in embed._halves(lib.store.cfg, ACCURATE).values():
        path.unlink()
    space = lambda free: monkeypatch.setattr(shutil, "disk_usage", lambda _: types.SimpleNamespace(free=free))

    def fetch(cfg, files, *_):
        asked.extend(f.name for f in files if f != embed.VOCAB)
        if files != [embed.VOCAB]:
            raise models.ModelMissing("开始下载了")
        return [home / embed.VOCAB.name]
    monkeypatch.setattr(models, "fetch", fetch)
    space(2 * ACCURATE.size)
    with pytest.raises(models.ModelMissing, match="要有 3.5 GB 空余，现在只有 3.3 GB"):
        embed.files(lib.store.cfg, ACCURATE)
    part = home / f"{ACCURATE.source.name}.part"
    with open(part, "wb") as f:
        f.truncate(500_000_000)  # 已经下好的不再算
    with pytest.raises(models.ModelMissing, match="开始下载了"):
        embed.files(lib.store.cfg, ACCURATE)
    part.replace(home / ACCURATE.source.name)
    space(ACCURATE.size)  # 只差拆开，放不下就不去核对 1.6 GB
    with pytest.raises(models.ModelMissing, match="硬盘空间不够"):
        embed.files(lib.store.cfg, ACCURATE)
    assert asked == [ACCURATE.source.name]


def test_a_file_put_in_by_hand_ends_the_download(lib, monkeypatch):
    cfg, home = lib.store.cfg, lib.store.cfg.data_dir / "models"
    for path in embed._halves(cfg, ACCURATE).values():
        path.unlink()
    (home / f"{ACCURATE.source.name}.part").write_bytes(b"x")
    (home / ACCURATE.source.name).write_bytes(_model()[0])
    assert embed.downloading(cfg, ACCURATE)
    embed.files(cfg, ACCURATE)
    assert embed.downloading(cfg, ACCURATE) is None and not list(home.glob("*.part"))


def test_only_close_matches_count():
    assert embed.close_enough(STANDARD, [(1, 0.10), (2, 0.08), (3, 0.068), (4, 0.06)]) == 2
    assert embed.close_enough(ACCURATE, [(1, 0.10), (2, 0.08), (3, 0.068), (4, 0.06)]) == 3
    assert embed.close_enough(STANDARD, [(1, 0.04), (2, 0.03)]) == 0  # 库里没有这种内容，就一张也不算
    assert embed.close_enough(STANDARD, []) == 0


@pytest.mark.parametrize("model, length", [(STANDARD, 512), (ACCURATE, 768)])
def test_query_removes_what_every_photo_shares(model, length):
    e = object.__new__(embed.Reader)
    e.model, shared = model, embed.common(model.name) / np.linalg.norm(embed.common(model.name))
    assert shared.shape == (length,)
    own = np.eye(length, dtype=np.float32)[0]
    own = own - shared * (own @ shared)
    own /= np.linalg.norm(own)
    e.text = lambda t: (0.8 * shared + 0.6 * own).astype(np.float32)
    # 只有“跟谁都像”那部分的照片得分低，真有这个内容的得分高
    assert e.query("海边的猫") @ shared < 0.1 < e.query("海边的猫") @ own


def test_semantic_search_pages_by_similarity(lib, client, monkeypatch):
    c = lib.store.conn
    ids = [r["id"] for r in c.execute("SELECT id FROM photos ORDER BY id")]
    feature = lambda: client.get("/api/v1/library").json()["features"]["semantic_search"]
    # 还没准备好时不报“没开启”，而是说正在准备
    waiting = client.get("/api/v1/photos", params={"semantic": "猫"})
    assert feature() == "preparing" and waiting.status_code == 409 and waiting.json()["error"]["details"]["reason"] == "preparing"
    look(lib)
    for n, r in enumerate(c.execute("SELECT content_id FROM photos ORDER BY id").fetchall()):
        c.execute("UPDATE embeddings SET vec=? WHERE content_id=?", (np.array([n, 1], dtype=np.float32).tobytes(), r["content_id"]))
    assert feature() == "ready"
    # 分数是 3、2、1、0：只有够得上最像那张七成的才列出，要看其余的得明说
    close = client.get("/api/v1/photos", params={"semantic": "猫"}).json()
    assert [p["id"] for p in close["photos"]] == [ids[3]] and close["total"] == 1 and close["less_similar"] == 3
    # 其余的可以接着往下取，不用从头再来
    more = client.get("/api/v1/photos", params={"semantic": "猫", "loose": "true", "cursor": close["less_similar_cursor"]}).json()
    assert [p["id"] for p in more["photos"]] == ids[2::-1] and more["next_cursor"] is None
    ask = {"semantic": "猫", "limit": 3, "loose": "true"}
    first = client.get("/api/v1/photos", params=ask).json()
    second = client.get("/api/v1/photos", params={**ask, "cursor": first["next_cursor"]}).json()
    assert [p["id"] for p in first["photos"] + second["photos"]] == ids[::-1] and first["total"] == 4
    similar = client.get("/api/v1/photos", params={"similar_to": ids[0]}).json()
    assert ids[0] not in [p["id"] for p in similar["photos"]] and similar["total"] == 3


def test_each_model_has_its_own_line_and_assistants_see_the_same(lib, client):
    """“更准确”的分数够得上最像那张的 0.65 就算相关，“标准”要 0.7。"""
    call = lambda name, **args: json.loads(client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}},
                                                       headers={"Accept": "application/json, text/event-stream"}).json()["result"]["content"][0]["text"])
    c, ids = lib.store.conn, [r[0] for r in lib.store.conn.execute("SELECT id FROM photos ORDER BY id")]
    for name, length, found in (("standard", 2, 1), ("accurate", 3, 2)):
        choose(lib, name)
        look(lib)
        for score, (content,) in zip((1, 0.68, 0.6, 0.5), c.execute("SELECT content_id FROM photos ORDER BY id").fetchall()):
            c.execute("UPDATE embeddings SET vec=? WHERE content_id=?", (np.array([score, 1, 0][:length], dtype=np.float32).tobytes(), content))
        for got in (client.get("/api/v1/photos", params={"semantic": "猫"}).json(), call("search_photos", semantic="猫", contact_sheet=False)):
            assert [p["id"] for p in got["photos"]] == ids[:found] and got["less_similar"] == SHOTS - found
        assert len(call("similar_photos", photo_id=ids[0], contact_sheet=False)["photos"]) == SHOTS - 1


def test_similar_to_caps_top_matches_and_pages_less_similar(lib, client):
    """找相似先列最像的 100 张，其余经 less_similar + loose 展开且不含原图；筛选后不足 100 张时全部列出。"""
    import math
    from pinejay.api import SIMILAR_TOP

    look(lib)
    other_count = SIMILAR_TOP + 24
    filtered_count = 30
    with lib.store.tx() as tx:
        tx.execute("DELETE FROM photos")
        tx.execute("DELETE FROM contents")
        tx.execute("DELETE FROM embeddings")
        target_cid = tx.execute(
            "INSERT INTO contents(fingerprint, added_at) VALUES('sim-target', '2023-05-01T09:00:00')").lastrowid
        target_id = tx.execute(
            "INSERT INTO photos(folder_id, dir, stem, content_id, formats, has_raw, added_at, taken_at, taken_src) "
            "VALUES(?, '', 'sim-target', ?, 'jpg', 0, '2023-05-01T09:00:00', '2023-05-01T09:00:00', 'camera')",
            (lib.folder_id, target_cid)).lastrowid
        tx.execute("INSERT INTO embeddings(content_id, model, vec) VALUES(?, ?, ?)",
                   (target_cid, STANDARD.name, np.array([1.0, 0.0], dtype=np.float32).tobytes()))
        other_ids = []
        for k in range(other_count):
            taken = "2023-05-01T10:00:00" if k < filtered_count else "2024-05-01T10:00:00"
            cid = tx.execute("INSERT INTO contents(fingerprint, added_at) VALUES(?, ?)", (f"sim-{k}", taken)).lastrowid
            pid = tx.execute(
                "INSERT INTO photos(folder_id, dir, stem, content_id, formats, has_raw, added_at, taken_at, taken_src) "
                "VALUES(?, '', ?, ?, 'jpg', 0, ?, ?, 'camera')",
                (lib.folder_id, f"sim-{k}", cid, taken, taken)).lastrowid
            theta = (k + 1) * (math.pi / 2) / (other_count + 1)
            vec = np.array([math.cos(theta), math.sin(theta)], dtype=np.float32)
            tx.execute("INSERT INTO embeddings(content_id, model, vec) VALUES(?, ?, ?)", (cid, STANDARD.name, vec.tobytes()))
            other_ids.append(pid)

    def walk(**params):
        got, first = [], None
        while True:
            r = client.get("/api/v1/photos", params=params).json()
            if first is None:
                first = r
            got += [p["id"] for p in r["photos"]]
            if not r["next_cursor"]:
                return got, first
            params = {**params, "cursor": r["next_cursor"]}

    # 超过 100 张：先列最像的 100 张，其余 24 张走 less_similar，且两段都不含原图
    strict_ids, first = walk(similar_to=target_id, limit=40)
    assert first["total"] == SIMILAR_TOP and first["less_similar"] == 24 and first["less_similar_cursor"]
    assert strict_ids == other_ids[:SIMILAR_TOP] and target_id not in strict_ids

    # 用 loose + less_similar_cursor 取其余照片，与前 100 张合并后不重不漏
    tail_ids, tail_first = walk(similar_to=target_id, loose="true", cursor=first["less_similar_cursor"], limit=10)
    assert tail_ids == other_ids[SIMILAR_TOP:] and target_id not in tail_ids
    assert "total" not in tail_first and "less_similar" not in tail_first
    assert strict_ids + tail_ids == other_ids and len(set(strict_ids + tail_ids)) == other_count

    # 直接 loose=true 从头取，返回全部其余照片且不含原图、不报 less_similar
    all_ids, all_first = walk(similar_to=target_id, loose="true", limit=60)
    assert all_ids == other_ids and all_first["total"] == other_count and "less_similar" not in all_first

    # 筛选后不足 100 张（原图也在 2023 年）：全部列出、不出现 less_similar 按钮、仍排除原图
    narrow = client.get("/api/v1/photos", params={"similar_to": target_id, "year": 2023}).json()
    assert narrow["total"] == filtered_count and narrow["less_similar"] == 0 and narrow["less_similar_cursor"] is None
    assert [p["id"] for p in narrow["photos"]] == other_ids[:filtered_count] and target_id not in [p["id"] for p in narrow["photos"]]
