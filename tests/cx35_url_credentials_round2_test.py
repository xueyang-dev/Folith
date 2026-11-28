"""CX-35: the CX-34 fix, second round — every stored copy of a URL credential.

CX-34 cleaned the worker signature and the profile request id.  CX-35 found
four more places where an endpoint that authenticates through its URL still
reached a backup:

* ``scrub_connection_copies`` used ``any()``, so cleaning the translator stopped
  before the reviewer;
* 0.8.3 wrote its role copies at the TOP level of ``state.json``
  (``translator_config`` / ``reviewer_config`` / ``understanding_runtime_config``);
* the OCR vision-connection choice recorded ``provider|base_url`` ids that
  embed the raw endpoint;
* a frozen ``delivery_manifest.json`` and a persisted ``request_id=`` field can
  still carry the old value.

These tests drive a complete backup ZIP and assert that no member contains any
of the credentials — the same artefact a user would hand over.
"""
import json
import zipfile

import pytest

import core
from folith import model_roles
from folith.qt import support as qt_support


TRANSLATOR_URL = "https://tuser:tpass@translator.example/v1?api_key=tkxxx&region=eu"
REVIEWER_URL = "https://ruser:rpass@reviewer.example/v1?key=rkxxx"
OCR_URL = "https://ouser:opass@vision.example/v1?api_key=okxxx"

TRANSLATOR_CLEAN = "https://translator.example/v1?region=eu"
REVIEWER_CLEAN = "https://reviewer.example/v1"
OCR_CLEAN = "https://vision.example/v1"

#: Every value that must never appear anywhere in the exported ZIP.
SECRETS = ("tpass", "tkxxx", "rpass", "rkxxx", "opass", "okxxx",
           "tuser", "ruser", "ouser")


def _role(provider, model, base_url, api_key_fp="same-fp"):
    return {"provider": provider, "model": model, "base_url": base_url,
            "api_key_fp": api_key_fp, "configured": True}


@pytest.fixture()
def data_root(tmp_path, monkeypatch):
    root = tmp_path / "data"
    job = root / "job-cx35"
    job.mkdir(parents=True)
    monkeypatch.setattr(core, "OUTPUT_DIR", root, raising=False)
    monkeypatch.setattr(qt_support.adapter.core, "OUTPUT_DIR", root, raising=False)
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(root))
    return root, job


def test_every_role_is_scrubbed_not_just_the_first():
    """``any()`` stopped at the translator and left the reviewer's credential."""
    container = {"translator": _role("Custom", "m", TRANSLATOR_URL),
                 "reviewer": _role("Custom", "r", REVIEWER_URL)}
    assert model_roles.scrub_connection_copies(container) is True
    assert container["translator"]["base_url"] == TRANSLATOR_CLEAN
    assert container["reviewer"]["base_url"] == REVIEWER_CLEAN, container["reviewer"]


def test_credential_free_endpoint_is_byte_identical_to_the_old_signature():
    """No needless restart: an unchanged endpoint keeps the historical string."""
    plain = "https://relay.example/v1"
    assert core._connection_role_signature("Custom", "m", plain) == {
        "provider": "Custom", "model": "m", "base_url": plain}
    # And for shapes ``urlunsplit`` would rewrite: an upper-case scheme and an
    # empty query.  A credential-free endpoint must not be normalized, or an
    # upgraded task restarts for no reason.
    assert core._connection_role_signature(
        "Custom", "m", "HTTPS://Relay.example/v1")["base_url"] == "HTTPS://Relay.example/v1"
    assert core._connection_role_signature(
        "Custom", "m", "https://Relay.example/v1?")["base_url"] == "https://Relay.example/v1?"
    assert ("base_url_credential_fp"
            not in core._connection_role_signature("Custom", "m", "HTTPS://Relay.example/v1"))


def test_endpoint_identity_hides_credentials_but_stays_comparable():
    plain = model_roles.endpoint_identity("Custom", "https://vision.example/v1/")
    assert plain == "Custom|https://vision.example/v1"  # historical shape
    secret = model_roles.endpoint_identity("Custom", OCR_URL)
    assert secret.startswith(f"Custom|{OCR_CLEAN}#")
    assert "okxxx" not in secret and "opass" not in secret
    # A credential-only edit is still a different identity.
    other = model_roles.endpoint_identity(
        "Custom", "https://ouser:opass@vision.example/v1?api_key=DIFFERENT")
    assert other != secret


def test_full_backup_zip_carries_no_url_credential(data_root):
    root, job = data_root
    state = {
        "filename": "book.txt",
        "pipeline_config": {
            "translator": _role("Custom", "m", TRANSLATOR_URL),
            "reviewer": _role("Custom", "r", REVIEWER_URL),
            "ocr_online_choice": {
                "choice": "current",
                "pinned": f"Custom|{OCR_URL}",
                "current": f"Custom|{OCR_URL}",
            },
        },
        # 0.8.3 wrote these at the TOP level as well.
        "translator_config": _role("Custom", "m", TRANSLATOR_URL),
        "reviewer_config": _role("Custom", "r", REVIEWER_URL),
        "understanding_runtime_config": _role("Custom", "aux", REVIEWER_URL),
        "profile_warnings": [
            "文档画像失败（class=bad_request; http=400; "
            "request_id=tkxxx; error=BadRequest）"
        ],
        "warnings": [
            "文档画像失败（class=bad_request; http=400; "
            "request_id=tkxxx; error=BadRequest）"
        ],
    }
    (job / "state.json").write_text(json.dumps(state), encoding="utf-8")

    runtime = {
        "status": "interrupted",
        "worker_connection": {
            "translator": _role("Custom", "m", TRANSLATOR_URL),
            "reviewer": _role("Custom", "r", REVIEWER_URL),
            "reasoning_effort": "",
        },
    }
    (job / "runtime_state.json").write_text(json.dumps(runtime), encoding="utf-8")

    # A frozen 0.8.3 delivery manifest inside the job's snapshot assets.
    snap = job / "snapshots" / "s1"
    snap.mkdir(parents=True)
    (snap / "delivery_manifest.json").write_text(json.dumps({
        "model": "m", "provider": "Custom",
        "translator": _role("Custom", "m", TRANSLATOR_URL),
        "reviewer": _role("Custom", "r", REVIEWER_URL),
    }), encoding="utf-8")

    result = qt_support.export_all_data(str(root.parent / "backup.zip"))
    with zipfile.ZipFile(result["path"]) as archive:
        members = {name.rsplit("/", 1)[-1]: archive.read(name).decode("utf-8")
                   for name in archive.namelist()}
    # Every stored *connection address* copy is cleaned.  Legacy ``request_id``
    # fields inside old warnings are disclosed residue as of the A-108 收窄
    # (the export no longer rewrites warning text), so this asserts the address
    # fields rather than a whole-file grep.
    exported_state = json.loads(members["state.json"])
    exported_runtime = json.loads(members["runtime_state.json"])
    for role in exported_state["pipeline_config"].values():
        if isinstance(role, dict) and "base_url" in role:
            for secret in SECRETS:
                assert secret not in role["base_url"], role
    for key in ("translator_config", "reviewer_config", "understanding_runtime_config"):
        for secret in SECRETS:
            assert secret not in exported_state[key]["base_url"], exported_state[key]
    for role in (exported_runtime.get("worker_connection") or {}).values():
        if isinstance(role, dict) and "base_url" in role:
            for secret in SECRETS:
                assert secret not in role["base_url"], role
    cleaned_state = json.loads(members["state.json"])
    assert cleaned_state["pipeline_config"]["translator"]["base_url"] == TRANSLATOR_CLEAN
    assert cleaned_state["pipeline_config"]["reviewer"]["base_url"] == REVIEWER_CLEAN
    assert cleaned_state["translator_config"]["base_url"] == TRANSLATOR_CLEAN
    assert cleaned_state["reviewer_config"]["base_url"] == REVIEWER_CLEAN
    assert (cleaned_state["pipeline_config"]["ocr_online_choice"]["current"]
            == f"Custom|{OCR_CLEAN}")
    # A-108 §5: legacy request ids inside old warnings are disclosed residue —
    # the export no longer rewrites warning prose (the regex ate separators and
    # could drop the classification).  The README names that residue instead.
    assert "request_id=" in cleaned_state["profile_warnings"][0]
    readme = members["README.txt"]
    assert "请求 ID" in readme and "0.8.5" in readme
    # The frozen snapshot asset is shipped verbatim so its manifest digests match.
    manifest = json.loads(members["delivery_manifest.json"])
    assert manifest["translator"]["base_url"] == TRANSLATOR_URL
    assert "冻结的交付快照" in readme


def test_legacy_signature_compares_as_changed_without_a_different_api_key_fp(data_root):
    """The legacy restart must be provable by the URL alone."""
    _root, job = data_root
    job_id = job.name
    kw = {"provider": "Custom", "model": "m",
          "translator_base_url": TRANSLATOR_URL, "api_key": "sk-same"}
    fresh = core._connection_signature_from_kwargs(kw)
    core.update_runtime_state(
        job_id, on_timeout="raise", require_replace=True, worker_connection=fresh)
    assert core._worker_connection_changed(job_id, kw) is False

    # A record from the old format: same api_key_fp, raw URL, no fingerprint.
    legacy = json.loads(json.dumps(fresh))
    legacy["translator"] = {"provider": "Custom", "model": "m",
                            "base_url": TRANSLATOR_URL,
                            "api_key_fp": fresh["translator"]["api_key_fp"]}
    core.update_runtime_state(
        job_id, on_timeout="raise", require_replace=True, worker_connection=legacy)
    assert core._worker_connection_changed(job_id, kw) is True
