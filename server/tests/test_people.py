"""人物：用假的找脸程序给出已知的脸，检查分组、起名、合并、移出，以及重建后还在不在。"""
import io
import threading

import numpy as np
import pytest
from PIL import Image

from pinejay import models, people, preview, settings
from pinejay.indexer import Context, Indexer

from .conftest import make_photo

ANN, BOB, CAT = 0, 1, 2


def face(who: int, n: int, x=0.2, like=0.8) -> dict:
    """同一个 who 的脸互相相似度约为 like²，不同的人约为 0。"""
    v = np.random.default_rng(1000 * who + n).normal(size=128)
    v[:8] = 0
    v = v / np.linalg.norm(v) * (1 - like ** 2) ** 0.5
    v[who] = like
    return {"x": x, "y": 0.3, "w": 0.2, "h": 0.25, "score": 0.9, "vec": v.astype(np.float32)}


class Finder:
    """按预览内容认出是哪张测试照片。"""

    def __init__(self, store, found: dict):
        self.store, self.found = store, found
        self.by_data = {
            bytes(data): store.conn.execute(
                "SELECT f.name FROM files f JOIN contents c ON c.id=f.content_id WHERE c.fingerprint=?",
                (fp,),
            ).fetchone()[0]
            for fp, data in store.preview_conn.execute("SELECT fingerprint, data FROM previews WHERE kind='preview'")
        }

    def faces(self, source):
        name = self.by_data[bytes(source)]
        return self.found.get(name.split(".")[0], [])


@pytest.fixture
def family(library):
    found = {f"ann{i}": [face(ANN, i)] for i in range(5)} | {f"bob{i}": [face(BOB, i)] for i in range(4)}
    found |= {f"both{i}": [face(ANN, 50 + i, x=0.1), face(BOB, 50 + i, x=0.6)] for i in range(2)}
    found |= {"stranger": [face(CAT, 1)], "view": []}
    for i, name in enumerate(found):
        make_photo(library.root / f"{name}.jpg", seed=i + 1)
    library.index()
    settings.update(library.store, {"people_enabled": True})
    library.found = found
    return library


def scan(library, limit=100) -> int:
    ctx, n = Context(library.store, threading.Event()), 0
    try:
        while done := people.run(ctx, limit, Finder(library.store, library.found)):
            n += done
    finally:
        ctx.close()
    return n


def names(library, client, person_id) -> set[str]:
    ids = [p["id"] for p in client.get("/api/v1/photos", params={"person_id": person_id, "limit": 500}).json()["photos"]]
    return {library.store.conn.execute("SELECT stem FROM photos WHERE id=?", (i,)).fetchone()[0] for i in ids}


def listed(client, **params):
    return client.get("/api/v1/people", params=params).json()["people"]


EXPECTED = [{"ann0", "ann1", "ann2", "ann3", "ann4", "both0", "both1"}, {"bob0", "bob1", "bob2", "bob3", "both0", "both1"}]


@pytest.mark.parametrize("batch", [3, 100])
def test_faces_are_grouped_whatever_the_batch_size(family, client, batch):
    assert scan(family, batch) == 13
    groups = listed(client)
    assert [names(family, client, g["id"]) for g in groups] == EXPECTED, "只出现一次的路人不该成组"
    assert [(g["name"], g["photos"]) for g in groups] == [(None, 7), (None, 6)]
    r = client.get(groups[0]["face_url"])
    assert r.status_code == 200 and Image.open(io.BytesIO(r.content)).size == (240, 240)
    assert scan(family) == 0


def test_names_can_be_searched_and_show_on_photos(family, client):
    scan(family)
    ann, bob = listed(client)
    assert client.patch(f"/api/v1/people/{ann['id']}", json={"name": " 安安 "}).json()["name"] == "安安"
    r = client.patch(f"/api/v1/people/{bob['id']}", json={"name": "安安"})
    assert r.status_code == 409 and r.json()["error"]["details"] == {"person_id": ann["id"]}
    client.patch(f"/api/v1/people/{bob['id']}", json={"name": "波波"})
    found = lambda q: client.get("/api/v1/photos", params={"q": q}).json()["photos"]
    assert len(found("安安")) == 7 and len(found("安安 波波")) == 2
    detail = client.get(f"/api/v1/photos/{family.id('both0.jpg')}").json()
    assert [p["name"] for p in detail["people"]] == ["安安", "波波"]
    settings.update(family.store, {"people_enabled": False})
    assert client.get(f"/api/v1/photos/{family.id('both0.jpg')}").json()["people"] == []


def test_new_photos_join_the_named_person(family, client):
    scan(family)
    ann = listed(client)[0]
    client.patch(f"/api/v1/people/{ann['id']}", json={"name": "安安"})
    make_photo(family.root / "ann9.jpg", seed=99)
    family.found["ann9"] = [face(ANN, 9)]
    family.index()
    assert scan(family) == 1
    assert "ann9" in names(family, client, ann["id"])


def test_wrong_photo_stays_out_and_hidden_groups_disappear(family, client):
    scan(family)
    ann, bob = listed(client)
    r = client.post(f"/api/v1/people/{ann['id']}/remove", json={"photo_ids": [family.id("ann0.jpg")]})
    assert r.json()["photos"] == 6
    with family.store.tx() as c:
        people.group(c)
    assert "ann0" not in names(family, client, ann["id"]), "移出后不能又被自动归回来"
    client.patch(f"/api/v1/people/{bob['id']}", json={"hidden": True})
    assert [p["id"] for p in listed(client)] == [ann["id"]]
    assert [p["id"] for p in listed(client, hidden="true")] == [bob["id"]]
    assert [p["id"] for p in client.get(f"/api/v1/photos/{family.id('both0.jpg')}").json()["people"]] == [ann["id"]]


def test_merge_keeps_the_name(family, client):
    scan(family)
    ann, bob = listed(client)
    client.patch(f"/api/v1/people/{bob['id']}", json={"name": "波波"})
    r = client.post(f"/api/v1/people/{ann['id']}/merge", json={"person_ids": [bob["id"]]}).json()
    assert (r["name"], r["photos"]) == ("波波", 11)
    assert client.get(f"/api/v1/people/{bob['id']}").status_code == 404


def test_user_choices_survive_a_rebuilt_library(family, client):
    scan(family)
    ann, bob = listed(client)
    client.patch(f"/api/v1/people/{ann['id']}", json={"name": "安安"})
    client.post(f"/api/v1/people/{ann['id']}/remove", json={"photo_ids": [family.id("ann0.jpg")]})
    client.patch(f"/api/v1/people/{bob['id']}", json={"hidden": True})
    family.rebuild()
    family.index()
    scan(family, 4)
    rows = {r["name"]: r for r in people.listing(family.store.conn)}
    assert rows["安安"]["id"] == ann["id"] and rows["安安"]["photos"] == 6 and len(rows) == 1
    assert [(p["id"], p["photos"]) for p in people.listing(family.store.conn, hidden=True)] == [(bob["id"], 6)]


def test_two_alike_faces_in_one_photo_are_two_people(library):
    library.found = {f"twins{i}": [face(ANN, i, x=0.1), face(ANN, 100 + i, x=0.6)] for i in range(4)}
    for i, name in enumerate(library.found):
        make_photo(library.root / f"{name}.jpg", seed=i + 1)
    library.index()
    settings.update(library.store, {"people_enabled": True})
    scan(library)
    assert [p["photos"] for p in people.listing(library.store.conn)] == [4, 4]


def test_off_by_default_and_missing_model_does_not_stop_the_rest(library, client, monkeypatch, tmp_path):
    make_photo(library.root / "a.jpg")
    library.index()
    ctx = Context(library.store, threading.Event())
    assert client.get("/api/v1/library").json()["features"]["people"] == "off"
    assert people.run(ctx, 10, finder=object()) == 0
    settings.update(library.store, {"people_enabled": True})
    monkeypatch.setenv("PINEJAY_MODEL_URL", (tmp_path / "nowhere").as_uri() + "/{name}")
    indexer = Indexer(library.store)
    preview.run_large(ctx, 10)
    assert indexer._insight_round(ctx) == 0
    assert "下载不了" in indexer.status()["insight"]["people_problem"]
    ctx.close()


def test_a_tampered_model_is_refused(cfg, monkeypatch, tmp_path):
    for f in people.FILES:
        (tmp_path / f.name).write_bytes(b"not the model")
    monkeypatch.setenv("PINEJAY_MODEL_URL", tmp_path.as_uri() + "/{name}")
    with pytest.raises(models.ModelMissing, match="不完整"):
        models.fetch(cfg, people.FILES)
    assert not list((cfg.data_dir / "models").iterdir())
