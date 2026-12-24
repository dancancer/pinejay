"""从模型文件里只留下算某一项结果要用的部分。

看图和读字放在同一个模型文件里，onnxruntime 每次都会把两半算一遍（它的“只算需要的”开关只在训练版里有效），
搜一句话有九成时间花在看一张空图上。这里直接按 protobuf 格式挑出需要的步骤和参数，不必为此多装一个 onnx。
"""
import mmap
import os
from pathlib import Path

# 用到的字段编号，见 onnx.proto
GRAPH, NODE, INITIALIZER, INPUT, OUTPUT = 7, 1, 5, 11, 12
NODE_INPUT, NODE_OUTPUT, TENSOR_NAME, VALUE_NAME = 1, 2, 8, 1


def _varint(buf, at: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        b = buf[at]
        at += 1
        value |= (b & 0x7F) << shift
        if b < 0x80:
            return value, at
        shift += 7


def _fields(buf):
    """逐个给出（字段编号, 整段, 内容）；内容只对带长度的字段有意义。"""
    at = 0
    while at < len(buf):
        start = at
        key, at = _varint(buf, at)
        kind = key & 7
        if kind == 0:
            body = at
            _, at = _varint(buf, at)
        elif kind == 2:
            size, body = _varint(buf, at)
            at = body + size
        elif kind in (1, 5):
            body, at = at, at + (8 if kind == 1 else 4)
        else:
            raise ValueError("不是能识别的模型文件")
        yield key >> 3, buf[start:at], buf[body:at]


def _names(buf, number: int) -> list[str]:
    return [str(body, "utf-8") for n, _, body in _fields(buf) if n == number]


def _pack(number: int, parts: list) -> list:
    size, head = sum(map(len, parts)), bytearray([number << 3 | 2])
    while size >= 0x80:
        head.append(size & 0x7F | 0x80)
        size >>= 7
    head.append(size)
    return [head, *parts]


def split(model: Path, halves: dict[str, Path]) -> None:
    """把 model 按 halves 里的 {要算的项: 存到哪里} 拆开。大的有 1.6 GB，边读边写，不整个放进内存。"""
    with open(model, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as whole:
        for output, path in halves.items():
            part = path.with_name(path.name + ".part")
            try:
                with open(part, "wb") as target:
                    target.writelines(keep(whole, output))
                    target.flush()
                    os.fsync(target.fileno())  # 以后不再核对内容，改名前要确实写进硬盘，断电也不会留下半个
                part.replace(path)
            finally:
                part.unlink(missing_ok=True)


def keep(model, output: str) -> list:
    """返回只能算 output 这一项的模型，分成若干段，依次接起来就是；步骤的先后、参数都不变，结果与完整模型相同。"""
    top = list(_fields(memoryview(model)))
    graph = [(n, whole, body) for n, _, g in top if n == GRAPH for n, whole, body in _fields(g)]
    makers = {name: i for i, (n, _, body) in enumerate(graph) if n == NODE for name in _names(body, NODE_OUTPUT) if name}
    wanted, steps, todo = set(), set(), [output]
    while todo:
        name = todo.pop()
        if name in wanted:
            continue
        wanted.add(name)
        step = makers.get(name)
        if step is not None and step not in steps:
            steps.add(step)
            todo += _names(graph[step][2], NODE_INPUT)
    if not steps:
        raise ValueError(f"模型里没有 {output}")

    def used(i: int, number: int, body) -> bool:
        if number == NODE:
            return i in steps
        if number == INITIALIZER:
            return _names(body, TENSOR_NAME)[0] in wanted
        if number == INPUT:
            return _names(body, VALUE_NAME)[0] in wanted
        return number != OUTPUT or _names(body, VALUE_NAME)[0] == output

    cut = _pack(GRAPH, [whole for i, (n, whole, body) in enumerate(graph) if used(i, n, body)])
    return [part for n, whole, _ in top for part in (cut if n == GRAPH else [whole])]
