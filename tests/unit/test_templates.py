"""Sprint 10, P7-T6: encrypted template store, enrolment and verification.

Evidence: synthetic (synthetic irises, temporary data dirs). P7 gate: no plaintext
template; forged/moved template rejected; deletion through delete-subject; enrolment
requires passing quality; results and events never carry the gallery score list.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("cv2")

from fixtures.synth_eye import EyeParams, make_eye  # noqa: E402
from iriskey.app.biometrics import (  # noqa: E402
    EnrollmentRefused,
    Gallery,
    ThresholdSpec,
    enroll,
    identify,
    verify,
)
from iriskey.core.sealed import DataKey  # noqa: E402
from iriskey.modules.eye.detector import PupilDetector  # noqa: E402
from iriskey.sinks.datadir import DataDir, delete_subject  # noqa: E402
from iriskey.sinks.templates import MAGIC, TemplateError, TemplateRecord, TemplateStore  # noqa: E402
from iriskey.vision.iris import (  # noqa: E402
    MATCHER_VERSION,
    Circle,
    IrisCode,
    IrisSegmenter,
    encode,
    normalize,
)
from iriskey.vision.iris.template import (  # noqa: E402
    CODE_FORMAT,
    TemplateFormatError,
    from_payload,
    to_payload,
)

THRESHOLD = ThresholdSpec(  # synthetic-only test value; the real one comes from P7-T7 (A26)
    0.32, CODE_FORMAT, MATCHER_VERSION, 0.05, 20, 60, 1710, "docs/reports/test.md"
)
# A search needs a far lower FMR than a 1:1 check (ISSUE-070): THRESHOLD's 5 % is refused.
SEARCH = ThresholdSpec(
    0.32, CODE_FORMAT, MATCHER_VERSION, 0.002, 100, 300, 44_550, "docs/reports/test.md"
)
_CODES: dict[tuple[int, int], IrisCode] = {}


def _code(person: int, take: int = 0) -> IrisCode:
    if (person, take) not in _CODES:
        kw = {} if take == 0 else {"pupil_axes": (64.0, 64.0), "iris_rotation": 2.0}
        img, _ = make_eye(
            EyeParams(iris_pattern=person, iris_texture=14.0, seed=person * 7 + take, **kw)
        )
        p = PupilDetector().detect(img)
        assert p is not None
        seg = IrisSegmenter().segment(img, Circle(p.cx, p.cy, p.diameter / 2))
        assert seg is not None
        _CODES[(person, take)] = encode(normalize(img, seg))
    return _CODES[(person, take)]


@pytest.fixture
def data(tmp_path: Path) -> DataDir:
    root = tmp_path / "data"
    root.mkdir(mode=0o700)
    return DataDir(root, reserve_bytes=0, key=DataKey.generate())


def _store(data: DataDir, subject: str = "s001") -> TemplateStore:
    return TemplateStore(data.for_subject(subject))


# --- payload format ------------------------------------------------------------------------


def test_payload_round_trip_and_format_version() -> None:
    code = _code(1)
    payload = to_payload(code)
    assert len(payload) == 3584
    back = from_payload(CODE_FORMAT, payload)
    assert np.array_equal(back.bits, code.bits) and np.array_equal(back.mask, code.mask)
    with pytest.raises(TemplateFormatError):
        from_payload("iris-a24-v2", payload)  # another code format: re-enrol, never compare
    with pytest.raises(TemplateFormatError):
        from_payload(CODE_FORMAT, payload[:-1])
    bits = bytearray(payload)
    bits[0] = 0xFF  # a set bit where the mask says "unusable"
    mask_start = len(payload) // 2
    bits[mask_start] = 0x00
    with pytest.raises(TemplateFormatError, match="masked"):
        from_payload(CODE_FORMAT, bytes(bits))


# --- store: encryption, binding, forgery -----------------------------------------------------


def test_a_template_is_sealed_on_disk(data: DataDir) -> None:
    store = _store(data)
    name = enroll(store, _code(1), quality_passed=True, quality={"iris_px": 166.0})
    path = store._dir.root / f"{name}.iktpl"
    raw = path.read_bytes()
    assert not raw.startswith(MAGIC) and MAGIC not in raw  # no plaintext header
    assert to_payload(_code(1))[:64] not in raw  # no plaintext bits
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600
    rec = store.load(name)
    assert rec.code_format == CODE_FORMAT and rec.quality == {"iris_px": 166.0}


def test_a_store_needs_a_key_and_a_subject_folder(tmp_path: Path, data: DataDir) -> None:
    root = tmp_path / "plain"
    root.mkdir(mode=0o700)
    plain = DataDir(root, allow_plaintext=True).for_subject("s001")
    with pytest.raises(TemplateError, match="encrypted"):
        TemplateStore(plain)
    with pytest.raises(TemplateError, match="subject"):
        TemplateStore(data)  # the data root itself, not a subject folder


def test_a_template_moved_to_another_subject_is_refused(data: DataDir) -> None:
    a, b = _store(data, "s001"), _store(data, "s002")
    name = enroll(a, _code(1), quality_passed=True)
    shutil.copy(a._dir.root / f"{name}.iktpl", b._dir.root / f"{name}.iktpl")
    with pytest.raises(TemplateError, match="does not open"):
        b.load(name)
    renamed = a._dir.root / "tpl-renamed.iktpl"
    shutil.copy(a._dir.root / f"{name}.iktpl", renamed)
    with pytest.raises(TemplateError, match="does not open"):
        a.load("tpl-renamed")


@pytest.mark.parametrize("damage", ["flip", "truncate", "append", "plain"])
def test_a_forged_or_damaged_template_is_refused(data: DataDir, damage: str) -> None:
    store = _store(data)
    name = enroll(store, _code(2), quality_passed=True)
    path = store._dir.root / f"{name}.iktpl"
    raw = bytearray(path.read_bytes())
    if damage == "flip":
        raw[len(raw) // 2] ^= 0x01
    elif damage == "truncate":
        raw = raw[: len(raw) - 40]
    elif damage == "append":
        raw += b"\x00" * 64
    else:  # a plaintext template put in place of the sealed one
        rec = TemplateRecord(CODE_FORMAT, to_payload(_code(3)))
        raw = bytearray(MAGIC + b'{"code_format": "iris-a24-v1"}\n' + rec.payload)
    path.write_bytes(bytes(raw))
    with pytest.raises(TemplateError):
        store.load(name)
    result = verify(store, _code(2), THRESHOLD)  # a damaged gallery is never "no match"
    assert result.decision == "no_decision" and result.reason == "gallery_error"


def test_another_key_can_not_open_templates(tmp_path: Path, data: DataDir) -> None:
    name = enroll(_store(data), _code(1), quality_passed=True)
    other = DataDir(data.root, reserve_bytes=0, key=DataKey.generate())
    with pytest.raises(TemplateError):
        TemplateStore(other.for_subject("s001")).load(name)


@pytest.mark.parametrize("name", ["../s002/x", "tpl/../../x", "", "a" * 200, "x.iktpl"])
def test_template_names_can_not_leave_the_folder(data: DataDir, name: str) -> None:
    with pytest.raises(TemplateError):
        _store(data).load(name)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"code_format": "IRIS"},
        {"payload": b""},
        {"payload": "text"},
        {"quality": {"x": float("nan")}},
        {"quality": {"Bad Name": 1.0}},
        {"quality": {"ok": True}},
    ],
)
def test_bad_records_are_refused(kwargs: dict) -> None:
    base = {"code_format": CODE_FORMAT, "payload": b"\x01", "quality": {}}
    base.update(kwargs)
    with pytest.raises(TemplateError):
        TemplateRecord(**base)


def test_delete_subject_removes_its_templates(data: DataDir) -> None:
    store = _store(data, "s007")
    enroll(store, _code(4), quality_passed=True)
    enroll(store, _code(4, 1), quality_passed=True)
    keep = _store(data, "s008")
    enroll(keep, _code(5), quality_passed=True)
    result = delete_subject(data, "s007")
    assert result.files == 2
    assert not (data.root / "subjects" / "s007").exists()
    assert len(keep.names()) == 1


# --- enrolment and verification ---------------------------------------------------------------


def test_enrolment_requires_passing_quality(data: DataDir) -> None:
    store = _store(data)
    with pytest.raises(EnrollmentRefused):
        enroll(store, _code(1), quality_passed=False)
    with pytest.raises(EnrollmentRefused):
        enroll(store, _code(1), quality_passed=1)  # type: ignore[arg-type]
    hidden = IrisCode(_code(1).bits & 0, np.zeros_like(_code(1).mask))
    with pytest.raises(EnrollmentRefused, match="usable bits"):
        enroll(store, hidden, quality_passed=True)
    assert store.names() == []


def test_verify_and_identify_on_synthetic_irises(data: DataDir) -> None:
    stores = {s: _store(data, s) for s in ("s001", "s002", "s003")}
    for i, (_, store) in enumerate(stores.items()):
        enroll(store, _code(10 + i), quality_passed=True)
    genuine = verify(stores["s002"], _code(11, 1), THRESHOLD)
    assert genuine.decision == "match" and genuine.best_hd < 0.25 and genuine.templates == 1
    impostor = verify(stores["s001"], _code(11, 1), THRESHOLD)
    assert impostor.decision == "no_match" and impostor.best_hd > 0.38
    who = identify(stores.values(), _code(12, 1), SEARCH)
    assert who.subject == "s003"
    nobody = identify(stores.values(), _code(40), SEARCH)
    assert nobody.subject is None
    empty = verify(_store(data, "s009"), _code(11), THRESHOLD)
    assert empty.decision == "no_decision" and empty.best_hd is None


@pytest.mark.parametrize(
    "kw",
    [
        {"threshold": 0.5},
        {"threshold": float("nan")},
        {"threshold": True},
        {"target_fmr": 0.0},
        {"target_fmr": 0.001},  # < 3/1710: the data cannot show it
        {"target_fmr": 0.01},  # 1710 comparisons, but only 190 pairs of people (ISSUE-070)
        {"subjects": 2},
        {"report": "elsewhere.md"},
    ],
)
def test_a_threshold_spec_is_checked(kw: dict) -> None:
    base = dict(
        threshold=0.32,
        code_format=CODE_FORMAT,
        matcher=MATCHER_VERSION,
        target_fmr=0.05,
        subjects=20,
        genuine=60,
        impostor=1710,
        report="docs/reports/test.md",
    )
    base.update(kw)
    with pytest.raises(ValueError):
        ThresholdSpec(**base)  # type: ignore[arg-type]


def test_a_threshold_for_another_format_or_matcher_is_refused(data: DataDir) -> None:
    store = _store(data)
    other = ThresholdSpec(
        0.3, "iris-a24-v0", MATCHER_VERSION, 0.05, 20, 60, 1710, "docs/reports/t.md"
    )
    with pytest.raises(ValueError, match="threshold is for"):
        verify(store, _code(1), other)
    old = ThresholdSpec(0.3, CODE_FORMAT, "hdnorm-v0", 0.05, 20, 60, 1710, "docs/reports/t.md")
    with pytest.raises(ValueError, match="matcher"):
        verify(store, _code(1), old)
    with pytest.raises(TypeError):
        verify(store, _code(1), 0.3)  # type: ignore[arg-type]


def test_results_carry_no_score_list_and_pass_the_event_schema(data: DataDir) -> None:
    """P7 gate: events/logs never expose the gallery score list."""
    store = _store(data)
    for take in (0, 1):
        enroll(store, _code(13, take), quality_passed=True)
    result = verify(store, _code(13), THRESHOLD)
    fields = result.event_fields()
    assert set(fields) == {"decision", "reason", "templates", "demo"}  # no distance (A26)
    assert all(not isinstance(v, list | tuple | dict | np.ndarray) for v in fields.values())
    from iriskey.core.events import check_payload

    clean = check_payload("verify_result", fields)
    assert clean == fields  # scalars only: the event schema would refuse a list
    with pytest.raises(Exception, match="must be str"):
        check_payload("list_probe", {"scores": [0.1, 0.4]}, {"list_probe": frozenset({"scores"})})


# --- Sprint 10 review fixes -------------------------------------------------------------------


def test_a_failed_write_leaves_no_template(data: DataDir, monkeypatch: pytest.MonkeyPatch) -> None:
    """Code review: the "never half-written" promise had no test."""
    import iriskey.sinks.templates as tpl

    class Broken:
        def write(self, data: bytes) -> int:
            raise OSError("card full")

        def abort(self) -> None:
            pass

    store = _store(data)
    monkeypatch.setattr(tpl, "writer_for", lambda raw, key, path: (raw.close(), Broken())[1])
    with pytest.raises(OSError):
        enroll(store, _code(1), quality_passed=True)
    assert store.names() == [] and list(store._dir.root.iterdir()) == []


def test_a_crashed_save_leaves_only_a_temp_file_that_is_ignored_and_removed(
    data: DataDir,
) -> None:
    store = _store(data)
    leftover = store._dir.root / ".tpl-20260101T000000Z-0-abcdef.iktpl.tmp"
    leftover.write_bytes(b"torn")
    assert store.names() == []  # never seen as a template
    assert verify(store, _code(1), THRESHOLD).reason == "no_templates"
    enroll(store, _code(1), quality_passed=True)
    assert not leftover.exists() and len(store.names()) == 1


def _seal_plain(store: TemplateStore, name: str, plain: bytes) -> None:
    """A correctly sealed file with crafted contents (tests the parser behind the seal)."""
    from iriskey.core.sealed import writer_for as seal

    path = store._dir.path(name, ".iktpl")
    w = seal(path.open("wb"), store._dir.key, path)
    w.write(plain)
    w.close()


@pytest.mark.parametrize(
    "plain",
    [
        b"NOTTPL\n{}\n",
        MAGIC + b'{"code_format": "iris-a24-v1", "payload_bytes": 2}\nxx',  # missing key
        MAGIC + b'{"code_format": "iris-a24-v1", "payload_bytes": 3, "quality": {}}\nxx',
        MAGIC + b"x" * 5000,  # no header end
        MAGIC + b"not json\nxx",
    ],
)
def test_the_parser_behind_the_seal_is_strict(data: DataDir, plain: bytes) -> None:
    store = _store(data)
    _seal_plain(store, "tpl-crafted", plain)
    with pytest.raises(TemplateError):
        store.load("tpl-crafted")


def test_the_per_subject_template_limit(data: DataDir, monkeypatch: pytest.MonkeyPatch) -> None:
    import iriskey.sinks.templates as tpl

    monkeypatch.setattr(tpl, "MAX_TEMPLATES", 2)
    store = _store(data)
    enroll(store, _code(1), quality_passed=True)
    enroll(store, _code(1, 1), quality_passed=True)
    with pytest.raises(TemplateError, match="at most"):
        enroll(store, _code(1), quality_passed=True)


def test_identify_skips_a_damaged_subject_and_says_so(data: DataDir) -> None:
    good, bad = _store(data, "s001"), _store(data, "s002")
    enroll(good, _code(30), quality_passed=True)
    name = enroll(bad, _code(31), quality_passed=True)
    path = bad._dir.root / f"{name}.iktpl"
    path.write_bytes(path.read_bytes()[:-20])
    gallery = Gallery([good, bad])
    assert gallery.errors == {"damaged": 1}
    who = gallery.identify(_code(30, 1), SEARCH)
    assert who.subject == "s001" and who.skipped_subjects == 1
    assert gallery.verify("s002", _code(31, 1), THRESHOLD).reason == "gallery_error"
    assert set(who.event_fields()) == {"identified", "skipped"}


def test_an_old_format_template_marks_the_subject_stale(data: DataDir) -> None:
    store = _store(data, "s003")
    rec = TemplateRecord("iris-a24-v0", to_payload(_code(32)))
    store.save(rec)
    gallery = Gallery([store])
    assert gallery.errors == {"stale_format": 1}
    assert gallery.verify("s003", _code(32), THRESHOLD).reason == "gallery_error"


def test_the_gallery_matches_like_the_plain_matcher(data: DataDir) -> None:
    from iriskey.vision.iris import hamming

    store = _store(data)
    enroll(store, _code(33), quality_passed=True)
    via_gallery = Gallery([store]).verify(store.subject, _code(33, 1), THRESHOLD)
    direct = hamming(_code(33), _code(33, 1))
    assert direct is not None and via_gallery.best_hd == direct.hd_norm


def test_looking_up_subjects_creates_no_folder(data: DataDir) -> None:
    """Architecture review: verify/identify of an unknown code left an empty folder."""
    assert data.existing_subject("s999") is None
    assert not (data.root / "subjects" / "s999").exists()
    _store(data, "s001")
    assert data.existing_subjects() == ["s001"]
    assert data.existing_subject("s001") is not None


def test_the_biometric_events_are_in_the_schema() -> None:
    from iriskey.core.events import EVENT_FIELDS, EventError, check_payload

    assert EVENT_FIELDS["verify_result"] == {
        "decision",
        "reason",
        "templates",
        "demo",
        "attempt_id",
        "input",
        "eye",  # a hidden code, never a word (A41)
    }
    check_payload("verify_result", {"decision": "match", "reason": "", "templates": 2})
    with pytest.raises(EventError):
        check_payload("verify_result", {"best_hd": 0.2})  # never a distance


# --- Sprint 11: liveness gate ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("quality", "liveness", "reason"),
    [
        (False, "live", "quality"),
        (True, None, "liveness"),  # skipped
        (True, "not_live", "liveness"),
        (True, "not_calibrated", "liveness"),
        (True, "invalid", "liveness"),  # e.g. non-monotonic timestamps
    ],
)
def test_a_match_is_refused_without_quality_and_liveness(
    data: DataDir, quality: bool, liveness: str | None, reason: str
) -> None:
    from iriskey.app.biometrics import Attempt, verify_attempt
    from iriskey.vision.liveness import Calibration, LivenessResult, evaluate

    store = _store(data)
    enroll(store, _code(34), quality_passed=True)
    gallery = Gallery([store])
    live = (
        None if liveness is None else LivenessResult(liveness, ("x",) if liveness != "live" else ())
    )
    result = verify_attempt(gallery, "s001", Attempt(_code(34, 1), quality, live, 5), THRESHOLD)
    assert result.decision == "no_decision" and result.reason == reason
    # A real pass comes only from evaluate() and covers the probe frame's time.
    cal = Calibration(0.08, 0.1, 0.6, 0.5, subjects=1, attempts=5, source="docs/reports/t.md")
    passed = evaluate(_plr_features(), cal, (0, 10))
    ok = verify_attempt(gallery, "s001", Attempt(_code(34, 1), True, passed, 5), THRESHOLD)
    assert ok.decision == "match"
    other = verify_attempt(gallery, "s001", Attempt(_code(34, 1), True, passed, 99), THRESHOLD)
    assert other.reason == "liveness"  # a pass from another capture is not reused
    forged = verify_attempt(
        gallery,
        "s001",
        Attempt(_code(34, 1), True, LivenessResult("live", (), (0, 10)), 5),
        THRESHOLD,
    )
    assert forged.reason == "liveness"


def _plr_features():  # type: ignore[no-untyped-def]
    from fixtures.synth_plr import PlrParams, make_plr
    from iriskey.vision.plr import features

    p = PlrParams()
    ts, d, _ = make_plr(p)
    return features(ts, d, p.onset_ns)


def test_identify_has_the_same_liveness_gate(data: DataDir) -> None:
    from iriskey.app.biometrics import Attempt, identify_attempt
    from iriskey.vision.liveness import Calibration, LivenessResult, evaluate

    store = _store(data)
    enroll(store, _code(35), quality_passed=True)
    gallery = Gallery([store])
    assert identify_attempt(gallery, Attempt(_code(35, 1), True, None, 5), SEARCH).subject is None
    forged = Attempt(_code(35, 1), True, LivenessResult("live", (), (0, 10)), 5)
    assert identify_attempt(gallery, forged, SEARCH).subject is None
    cal = Calibration(0.08, 0.1, 0.6, 0.5, subjects=1, attempts=5, source="docs/reports/t.md")
    good = Attempt(_code(35, 1), True, evaluate(_plr_features(), cal, (0, 10)), 5)
    assert identify_attempt(gallery, good, SEARCH).subject == "s001"


# --- ISSUE-070: every template searched adds false-match risk ----------------------------


def test_a_one_to_one_threshold_is_refused_for_a_search(data: DataDir) -> None:
    stores = [_store(data, s) for s in ("s001", "s002")]
    for i, store in enumerate(stores):
        enroll(store, _code(10 + i), quality_passed=True)
    gallery = Gallery(stores)
    with pytest.raises(ValueError, match="not valid for this gallery"):
        gallery.identify(_code(10, 1), THRESHOLD)
    assert gallery.identify(_code(10, 1), SEARCH).subject == "s001"
    # 0.002 per person: five people are 1 %, six are over the limit.
    assert SEARCH.false_match_bound([5] * 5) == pytest.approx(0.01)
    gallery._subjects = {f"s{k}": gallery._subjects["s001"] for k in range(6)}
    with pytest.raises(ValueError, match="6 people"):
        gallery.identify(_code(10, 1), SEARCH)


def test_more_templates_than_the_evaluation_compared_are_refused(data: DataDir) -> None:
    """The FMR was shown for at most 9 comparisons per pair of people, not for 10."""
    store = _store(data, "s001")
    assert THRESHOLD.pairs == 190 and THRESHOLD.templates_per_person == 9
    for _ in range(9):
        enroll(store, _code(10), quality_passed=True)
    assert verify(store, _code(10, 1), THRESHOLD).decision == "match"
    enroll(store, _code(10), quality_passed=True)
    result = verify(store, _code(10, 1), THRESHOLD)
    assert (result.decision, result.reason) == ("no_decision", "too_many_templates")


def test_the_two_rules_of_the_evidence_agree() -> None:
    """``app`` may not import ``bench`` (layering), so the bound exists twice."""
    from iriskey.bench.biometric_eval import demonstrable

    for people in (3, 20, 78, 200):
        pairs = people * (people - 1) // 2
        for target in (0.001, 0.0156, 0.0157, 0.02, 0.3, 0.7):
            try:
                ThresholdSpec(
                    0.3, CODE_FORMAT, MATCHER_VERSION, target, people, 60, 9 * pairs,
                    "docs/reports/t.md",
                )  # fmt: skip
                accepted = True
            except ValueError:
                accepted = False
            assert accepted == demonstrable(target, pairs), (people, target)
