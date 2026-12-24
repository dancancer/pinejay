"""把一句话切成中文 CLIP 认识的词片，规则与 BERT 的中文分词一致。"""
import unicodedata
from functools import lru_cache
from pathlib import Path

LIMIT = 52  # 模型训练时的最长长度，含首尾标记


def _is_cjk(ch: str) -> bool:
    c = ord(ch)
    return (0x4E00 <= c <= 0x9FFF or 0x3400 <= c <= 0x4DBF or 0x20000 <= c <= 0x2A6DF or 0x2A700 <= c <= 0x2CEAF
            or 0xF900 <= c <= 0xFAFF or 0x2F800 <= c <= 0x2FA1F)


def _is_mark(ch: str) -> bool:
    return 33 <= ord(ch) <= 47 or 58 <= ord(ch) <= 64 or 91 <= ord(ch) <= 96 or 123 <= ord(ch) <= 126 or unicodedata.category(ch).startswith("P")


def _pieces(text: str) -> list[str]:
    """按空白、标点和汉字切开。"""
    spaced = []
    for ch in text:
        if ch.isspace():
            spaced.append(" ")
        elif ch != "\ufffd" and unicodedata.category(ch)[0] != "C":
            spaced.append(f" {ch} " if _is_cjk(ch) else ch)
    plain = "".join(ch for ch in unicodedata.normalize("NFD", "".join(spaced)) if unicodedata.category(ch) != "Mn").lower()
    return "".join(f" {ch} " if _is_mark(ch) else ch for ch in plain).split()


@lru_cache(maxsize=2)
def _vocab(path: Path) -> dict[str, int]:
    # 词表里有的词本身就是特殊换行符，用 splitlines 会多切一刀，后面的编号全错
    return {word: i for i, word in enumerate(path.read_bytes().decode("utf-8").split("\n"))}


def encode(text: str, vocab_path: Path) -> list[int]:
    vocab, ids = _vocab(vocab_path), []
    for word in _pieces(text):
        start, parts = 0, []
        while start < len(word) and len(word) <= 100:
            end = next((e for e in range(len(word), start, -1) if ("##" if start else "") + word[start:e] in vocab), None)
            if end is None:
                parts = []
                break
            parts.append(vocab[("##" if start else "") + word[start:end]])
            start = end
        ids += parts or [vocab["[UNK]"]]
    return [vocab["[CLS]"], *ids[:LIMIT - 2], vocab["[SEP]"]]
