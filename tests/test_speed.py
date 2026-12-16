"""Parallel copies: still byte for byte, never two files on one name, and only as many
connections as actually make the job faster."""
import threading
import time

from pawtransfer import demo, store, transfer

from test_core import load, sha


def engine(st, **kw):
    return transfer.Engine(demo.open_source(demo.UDID), demo.UDID, st,
                           present=lambda: demo.UDID in demo.list_devices(),
                           more_source=lambda: demo.open_source(demo.UDID), **kw)


def test_parallel_copies_are_byte_identical(phone, tmp_path):
    (phone / "slow").write_text("15")                  # each read takes 15 ms, like a round trip over USB
    _, _, items, _ = load(phone)
    st = store.Store(tmp_path / "db.sqlite")
    eng = engine(st, tune_window=0.05)
    out = tmp_path / "out"
    res = eng.run(items, transfer.Options(dest=str(out), layout="none"))
    assert res.status == "done" and not res.failed
    assert eng.parallel > 1                            # the tuner did try more connections
    files = [p for p in out.rglob("*") if p.is_file()]
    assert not [p for p in files if p.name.endswith(".part")]
    assert res.copied == sum(len(i.files()) for i in items) == len(files)
    for it in items:
        for e in it.files():
            assert sha(out / e.name) == sha(phone / "DCIM" / e.rel), e.name


def test_same_name_twice_at_the_same_time_gets_two_names(phone, tmp_path):
    """IMG_0001 can exist in two DCIM folders; copied at once, neither may take the other's place."""
    (phone / "slow").write_text("30")
    a = phone / "DCIM" / "100APPLE" / "IMG_0001.HEIC"
    other = phone / "DCIM" / "101APPLE"
    other.mkdir(exist_ok=True)
    b = other / "IMG_0001.HEIC"
    b.write_bytes(a.read_bytes()[::-1])                # same name, same size, other bytes
    _, _, items, _ = load(phone)
    pair = [i for i in items if i.main.name == "IMG_0001.HEIC"]
    assert len(pair) == 2
    st = store.Store(tmp_path / "db.sqlite")
    eng = engine(st, tune_window=0.01)
    eng.parallel = 2
    out = tmp_path / "out"
    res = eng.run(pair, transfer.Options(dest=str(out), layout="none", live=False, edits=False))
    assert not res.failed, res.failed
    got = sorted(sha(p) for p in out.glob("IMG_0001*.HEIC"))
    assert got == sorted([sha(a), sha(b)])


def test_tuner_settles_on_the_fastest_level_it_measured(phone, tmp_path, monkeypatch):
    """A cable that carries one read at a time. More connections help only while one copy waits for the
    disk and another uses the cable; the tuner must keep a level only if it measured at least 10% faster,
    and never stay on one that measured slower."""
    bus = threading.Lock()
    real = demo._Reader.readinto

    def one_at_a_time(self, b):
        with bus:
            time.sleep(0.06)
            return real(self, b)

    monkeypatch.setattr(demo._Reader, "readinto", one_at_a_time)
    _, _, items, _ = load(phone)
    st = store.Store(tmp_path / "db.sqlite")
    eng = engine(st, tune_window=0.6)
    res = eng.run(items, transfer.Options(dest=str(tmp_path / "out"), layout="none"))
    assert not res.failed
    sp, k = eng.speeds, eng.parallel
    assert len(sp) >= 2, sp                                   # long enough to measure at least two levels
    assert all(sp[k] >= sp[j] * transfer.TUNE_GAIN for j in sp if j < k), sp      # each step up paid off
    assert all(sp[j] < sp[k] * transfer.TUNE_GAIN for j in sp if j > k), sp       # the next one did not


def test_cable_pulled_during_parallel_copy(phone, tmp_path):
    (phone / "slow").write_text("10")
    (phone / "cut-after").write_text(str(200_000))
    _, _, items, _ = load(phone)
    st = store.Store(tmp_path / "db.sqlite")

    def present():
        return demo._Reader.budget is None or demo._Reader.budget[0] > 0

    eng = transfer.Engine(demo.open_source(demo.UDID), demo.UDID, st, present=present,
                          more_source=lambda: demo.open_source(demo.UDID), tune_window=0.02)
    out = tmp_path / "out"
    res = eng.run(items, transfer.Options(dest=str(out), layout="none"))
    assert res.status == "interrupted"
    assert not list(out.rglob("*.part"))
    for p in out.rglob("*"):                            # whatever got its final name is complete and right
        if p.is_file():
            src = next(phone.glob(f"DCIM/*/{p.name}"))
            assert sha(p) == sha(src)
