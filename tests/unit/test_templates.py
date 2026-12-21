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
    enroll,
    identify,
    verify,
)
from iriskey.core.sealed import DataKey  # noqa: E402
from iriskey.modules.eye.detector import PupilDetector  # noqa: E402
from iriskey.modules.iris import Circle, IrisCode, IrisSegmenter, encode, normalize  # noqa: E402
from iriskey.modules.iris.template import (  # noqa: E402
    CODE_FORMAT,
    TemplateFormatError,
    from_payload,
    to_payload,
)
from iriskey.sinks.datadir import DataDir, delete_subject  # noqa: E402
from iriskey.sinks.templates import MAGIC, TemplateError, TemplateRecord, TemplateStore  # noqa: E402

THRESHOLD = 0.32  # synthetic-only test value; the real one comes from P7-T7 (A25)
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
    with pytest.raises(TemplateError):
        verify(store, _code(2), THRESHOLD)  # a damaged gallery is an error, not "no match"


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
    who = identify(stores.values(), _code(12, 1), THRESHOLD)
    assert who.subject == "s003"
    nobody = identify(stores.values(), _code(40), THRESHOLD)
    assert nobody.subject is None
    empty = verify(_store(data, "s009"), _code(11), THRESHOLD)
    assert empty.decision == "no_decision" and empty.best_hd is None


@pytest.mark.parametrize("bad", [0.0, 0.5, -1, float("nan"), True, "0.3"])
def test_the_threshold_must_be_a_real_number_in_range(data: DataDir, bad: object) -> None:
    with pytest.raises(ValueError):
        verify(_store(data), _code(1), bad)  # type: ignore[arg-type]


def test_results_carry_no_score_list_and_pass_the_event_schema(data: DataDir) -> None:
    """P7 gate: events/logs never expose the gallery score list."""
    store = _store(data)
    for take in (0, 1):
        enroll(store, _code(13, take), quality_passed=True)
    result = verify(store, _code(13), THRESHOLD)
    fields = result.event_fields()
    assert set(fields) == {"decision", "best_hd", "bits", "templates"}
    assert all(not isinstance(v, list | tuple | dict | np.ndarray) for v in fields.values())
    from iriskey.core.events import check_payload

    clean = check_payload("verify_result", fields, {"verify_result": frozenset(fields)})
    assert clean == fields  # scalars only: the event schema would refuse a list
    with pytest.raises(Exception, match="must be str"):
        check_payload(
            "verify_result", {"scores": [0.1, 0.4]}, {"verify_result": frozenset({"scores"})}
        )
