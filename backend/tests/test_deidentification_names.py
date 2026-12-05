"""The patient's name must be redacted even when the NER mistakes the patient ID for it.
Synthetic data only."""
import pytest

from src.ner import medical_ner
from src.security.deidentification import build_redaction_map, redact

TEXT = "Patient Name: Test Patient One\nPatient ID: DEMO-001\nHemoglobin: 9.8 g/dL"


def _ner(monkeypatch, *spans):
    """Stand in for GLiNER with fixed "patient name" spans, given as (text, score)."""
    class Model:
        def predict_entities(self, text, labels, threshold):
            return [{"label": "patient name", "text": t, "score": s} for t, s in spans]

    monkeypatch.setattr(medical_ner, "_get_model", lambda: Model())


def test_patient_id_does_not_replace_the_patient_name(monkeypatch):
    _ner(monkeypatch, ("Test Patient One", 0.70), ("DEMO-001", 0.46))
    assert medical_ner.extract_entities(TEXT)["patient"]["name"] == "Test Patient One"


def test_labelled_name_is_redacted_even_when_ner_picks_the_id():
    entities = {"patient": {"name": "DEMO-001"}}
    assert "Test Patient One" not in redact(TEXT, build_redaction_map(entities, TEXT))


def test_highest_scoring_name_span_wins(monkeypatch):
    _ner(monkeypatch, ("Asha Verma", 0.90), ("Hemoglobin", 0.45))
    assert medical_ner.extract_entities(TEXT)["patient"]["name"] == "Asha Verma"


def test_letters_only_patient_id_is_not_taken_as_the_name(monkeypatch):
    _ner(monkeypatch, ("Asha Verma", 0.50), ("DEMO-ABC", 0.80))
    text = "Patient Name: Asha Verma\nPatient ID: DEMO-ABC"
    assert medical_ner.extract_entities(text)["patient"]["name"] == "Asha Verma"


def test_only_id_like_spans_leaves_no_name(monkeypatch):
    _ner(monkeypatch, ("DEMO-001", 0.90))
    assert medical_ner.extract_entities(TEXT)["patient"]["name"] is None


@pytest.mark.parametrize("name", ["Test Patient One", "Asha Test", "Patient Verma"])
def test_names_containing_test_or_patient_are_redacted(name):
    text = f"Patient Name: {name}\nHemoglobin: 9.8 g/dL"
    assert name not in redact(text, build_redaction_map({}, text))


@pytest.mark.parametrize("value", ["Male", "N/A", "Patient Report", "Not Available"])
def test_placeholder_values_are_not_treated_as_names(value):
    text = f"Name: {value}\nHemoglobin: 9.8 g/dL"
    assert build_redaction_map({}, text) == {}


def test_patient_id_alone_is_not_registered_as_a_name():
    mapping = build_redaction_map({"patient": {"name": "DEMO-001"}}, "Patient ID: DEMO-001")
    assert mapping == {"DEMO-001": "[REDACTED_ID_1]"}  # as an ID, never as a NAME


# The four header layouts GLiNER was tried on. The NER is stubbed with the span it returned.
LAYOUTS = [
    "Patient Name: Asha Verma\nPatient ID: DEMO-001",
    "Patient Name    Asha Verma\nPatient ID    DEMO-001",
    "Patient Name: Asha Verma    Patient ID: DEMO-001",
    "Name / ID: Asha Verma / DEMO-001",
]


@pytest.mark.parametrize("header", LAYOUTS)
def test_ordinary_name_is_redacted_in_each_header_layout(monkeypatch, header):
    _ner(monkeypatch, ("Asha Verma", 0.87))
    text = header + "\nHemoglobin: 9.8 g/dL\nAsha reports fatigue."
    out = redact(text, build_redaction_map(medical_ner.extract_entities(text), text))
    assert "Asha" not in out and "Verma" not in out
    assert "Hemoglobin: 9.8 g/dL" in out


def _redacted(text, entities=None):
    return redact(text, build_redaction_map(entities or {}, text))


def test_not_provided_does_not_swallow_negations():
    out = _redacted("Name: Not Provided\nMalaria antigen: not detected")
    assert "antigen: not detected" in out


def test_label_words_are_not_redacted_on_their_own():
    out = _redacted("Patient Name: Asha Verma    Patient ID: DEMO-001\nPatient advised rest.")
    assert "Asha" not in out and "Verma" not in out
    assert "Patient advised rest." in out


def test_one_digit_ocr_misread_is_still_a_name(monkeypatch):
    _ner(monkeypatch, ("Ash4 Verma", 0.80))
    assert medical_ner.extract_entities("Hemoglobin: 9.8 g/dL")["patient"]["name"] == "Ash4 Verma"
    assert "Ash4 Verma" not in _redacted("Seen: Ash4 Verma today", {"patient": {"name": "Ash4 Verma"}})


@pytest.mark.parametrize("value", ["DEMO-001", "12345678", "DEMO-ABC"])
def test_ids_are_not_names(monkeypatch, value):
    _ner(monkeypatch, (value, 0.90))
    assert medical_ner.extract_entities("Patient ID: DEMO-ABC")["patient"]["name"] is None


@pytest.mark.parametrize("line, ident", [("Patient ID: AB-17", "AB-17"), ("UHID: 4412", "4412")])
def test_short_printed_ids_are_redacted(line, ident):
    out = _redacted(f"{line}\nSample for {ident} received.\nHemoglobin: 9.8 g/dL")
    assert ident not in out and "[REDACTED_ID_1]" in out
    assert "Hemoglobin: 9.8 g/dL" in out


@pytest.mark.parametrize("line", ["Patient ID: Not Provided", "Patient ID: 15", "MRN number pending"])
def test_unusable_id_values_do_not_damage_the_report(line):
    body = "Antigen not detected. Range 12.0 - 15.0. Result pending."
    assert _redacted(f"{line}\n{body}").endswith(body)


# NER finds no name at all, so only the labelled-line fallback can protect it.
@pytest.mark.parametrize("header", [
    "Patient Name: Asha Verma",
    "Patient Name - Asha Verma",
    "Patient Name  Asha Verma",
    "Patient Name\tAsha Verma",
], ids=["colon", "dash", "two_spaces", "tab"])
def test_fallback_alone_redacts_the_name(monkeypatch, header):
    _ner(monkeypatch)
    text = header + "\nHemoglobin: 9.8 g/dL"
    entities = medical_ner.extract_entities(text)
    assert entities["patient"]["name"] is None
    assert "Asha" not in _redacted(text, entities)


def test_column_headings_are_not_taken_as_a_name():
    text = "Name    Result    Unit    Reference\nUnit of measure per Reference range."
    assert _redacted(text) == text


def test_highest_scoring_name_wins_across_chunks(monkeypatch):
    chunks = []
    for name, score in (("City Ward", 0.45), ("Asha Verma", 0.92), ("Duty Nurse", 0.50)):
        _ner(monkeypatch, (name, score))
        chunks.append(medical_ner.extract_entities("Hemoglobin: 9.8 g/dL"))
    assert medical_ner.merge_chunk_entities(chunks)["patient"]["name"] == "Asha Verma"
