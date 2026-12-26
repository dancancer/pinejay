"""实测生成 720p 小视频的速度和对看照片的影响：uv run python bench/bench_small_video.py [张数]

1. 用 ffmpeg 合成一段 4K 60 帧 30 秒的 HEVC 10 位视频（testsrc2 加噪点，比纯色难压）。
2. 分别用显卡（有的话）和处理器（small.threads() 个线程、低优先级）生成，记下耗时。
3. 起一个真实的服务端独立进程（合成照片库），先量照片页接口的耗时，再一边用处理器生成一边量，比较中位数和最慢。
"""
import json
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx

from bench_api import fill
from pinejay import config, small, video
from pinejay.store import Store


def synth(path: Path, ffmpeg: str) -> None:
    subprocess.run([ffmpeg, "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=3840x2160:r=60:d=30,noise=alls=12:allf=t",
                    "-f", "lavfi", "-i", "sine=f=440:d=30", "-c:v", "libx265", "-preset", "ultrafast", "-pix_fmt", "yuv420p10le",
                    "-b:v", "80M", "-x265-params", "log-level=error", "-tag:v", "hvc1", "-c:a", "aac", "-shortest", str(path)], check=True)


def timed_encode(tools, src: Path, out: Path, enc: str, stop=lambda: False) -> float:
    info = video.probe(src, tools=tools)
    t = time.perf_counter()
    small.encode(tools, src, out, info, lambda: "stop" if stop() else "go", encoder=enc)
    return time.perf_counter() - t


def latencies(c: httpx.Client, rounds: int = 30) -> list[float]:
    spent = []
    for i in range(rounds):
        t = time.perf_counter()
        r = c.get("/photos", params={"limit": 100, "month": f"20{10 + i % 8:02d}-06"})
        spent.append((time.perf_counter() - t) * 1000)
        assert r.status_code == 200
        c.get("/photos/timeline")
    return spent


def main() -> None:
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 50_000
    tools = video.find_tools()
    assert tools.status == "ready", tools.message
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp, "uhd60.mp4")
        t = time.perf_counter()
        synth(src, tools.ffmpeg)
        print(f"合成 4K60 30 秒用了 {time.perf_counter() - t:.0f} 秒，{src.stat().st_size / 1e6:.0f} MB")
        hw = small.pick_encoder(tools, src, video.probe(src, tools=tools), Path(tmp))
        if hw != "cpu":
            print(f"显卡（{hw}）：{timed_encode(tools, src, Path(tmp, 'hw.mp4'), hw):.1f} 秒，输出 {Path(tmp, 'hw.mp4').stat().st_size / 1e6:.1f} MB")
        else:
            print("这台机器没有能用的显卡编码")
        print(f"处理器（{small.threads()} 线程，nice 10）：{timed_encode(tools, src, Path(tmp, 'cpu.mp4'), 'cpu'):.1f} 秒，"
              f"输出 {Path(tmp, 'cpu.mp4').stat().st_size / 1e6:.1f} MB")

        data = Path(tmp, "data")
        store = Store(config.Config(data))
        fill(store, n)
        store.close()
        p = subprocess.Popen([sys.executable, "-m", "pinejay", "--data-dir", str(data), "serve", "--desktop"],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            ready = json.loads(p.stdout.readline())
            with httpx.Client(base_url=ready["url"] + "/api/v1", headers={"Authorization": "Bearer " + ready["token"]}, timeout=60) as c:
                while c.get("/scan").json()["last_finished"] is None:
                    time.sleep(0.1)
                latencies(c, 5)
                idle = latencies(c)
                for enc in ([hw] if hw != "cpu" else []) + ["cpu"]:
                    done = threading.Event()

                    def background(enc=enc, done=done):
                        try:
                            timed_encode(tools, src, Path(tmp, f"bg-{enc}.mp4"), enc, done.is_set)
                        except video.VideoError:
                            pass  # 量完就停掉
                    th = threading.Thread(target=background)
                    th.start()
                    time.sleep(2)
                    busy = latencies(c)
                    done.set()
                    th.join()
                    print(f"照片页接口（{n} 张库，/photos 100 张 + 时间轴）：空闲中位 {statistics.median(idle):.1f} ms 最慢 {max(idle):.1f} ms；"
                          f"{enc} 生成时中位 {statistics.median(busy):.1f} ms 最慢 {max(busy):.1f} ms")
        finally:
            p.stdin.close()
            p.wait(15)


if __name__ == "__main__":
    main()
