import io
import zipfile

import pytest

from app.csv_imports import CandidateExtraction, ExtractedCandidate, parse_upload
from app.errors import AppError
from app.ingestion import Transcription, extract_file, spreadsheets


def package(files):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return output.getvalue()


@pytest.mark.parametrize("suffix", ["txt", "md", "csv", "tsv", "jsonl"])
def test_text_readers(suffix):
    result = extract_file(b"Recruiting policy", "policy." + suffix)
    assert result["pages"] == [(1, "Recruiting policy")]
    assert result["steps"][-1] == "Ready for chunking"


def test_html_strips_executable_content():
    result = extract_file(b"<h1>Policy</h1><script>secret()</script>", "a.html")
    assert result["pages"] == [(1, "Policy")]


def test_xml_entities_are_not_expanded():
    result = extract_file(b'<!DOCTYPE a [<!ENTITY x SYSTEM "file:///private">]><a>&x;</a>', "a.xml")
    assert result["pages"] == [] and result["warnings"]


def test_docx_and_pptx_text():
    docx = package(
        {"word/document.xml": '<w:document xmlns:w="w"><w:p><w:r><w:t>Policy</w:t></w:r></w:p></w:document>'}
    )
    assert extract_file(docx, "a.docx")["pages"] == [(1, "Policy")]
    pptx = package({"ppt/slides/slide1.xml": '<a:p xmlns:a="a"><a:t>Slide policy</a:t></a:p>'})
    assert extract_file(pptx, "a.pptx")["pages"] == [(1, "Slide policy")]


def test_xlsx_values_and_formula_handling():
    data = package(
        {
            "xl/worksheets/sheet1.xml": '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row><c r="A1" t="inlineStr"><is><t>name</t></is></c><c r="B1" t="inlineStr"><is><t>email</t></is></c></row><row><c r="A2" t="inlineStr"><is><t>Asha</t></is></c><c r="B2" t="inlineStr"><is><t>asha@example.com</t></is></c></row></sheetData></worksheet>'
        }
    )
    assert spreadsheets(data)[0][1][1][0] == "Asha"
    rows = parse_upload(data, "candidates.xlsx")
    assert rows[0]["cleaned"]["email"] == "asha@example.com" and not rows[0]["errors"]


def test_json_candidates():
    rows = parse_upload(
        b'[{"full_name":"Asha","email":"asha@example.com","skills":["Python","SQL"]}]', "candidates.json"
    )
    assert rows[0]["cleaned"]["name"] == "Asha"


def test_jsonl_bad_line_is_isolated():
    rows = parse_upload(b'{"name":"Asha","email":"asha@example.com"}\nnot json\n', "rows.jsonl")
    assert len(rows) == 2 and not rows[0]["errors"] and rows[1]["errors"]


def test_provider_schema_keeps_local_bounds():
    from pydantic import ValidationError

    from app.ai.provider import provider_schema

    schema = provider_schema(CandidateExtraction)
    assert "maxItems" not in str(schema)
    item = dict(name="A", email="a@example.com", source_section=1, evidence="A a@example.com")
    with pytest.raises(ValidationError):
        CandidateExtraction.model_validate({"candidates": [item] * 101})


def test_image_without_provider_stays_reviewable():
    result = extract_file(b"\x89PNG\r\n\x1a\n", "a.png")
    assert not result["pages"] and result["warnings"]


def test_vision_provider_output_and_failure():
    result = extract_file(
        b"\x89PNG\r\n\x1a\n", "a.png", True, lambda *args: Transcription(text="Visible text")
    )
    assert result["pages"] == [(1, "Visible text")]

    def fail(*args):
        raise AppError(503, "unavailable", "Provider unavailable")

    result = extract_file(b"\x89PNG\r\n\x1a\n", "a.png", True, fail)
    assert not result["pages"] and "Provider unavailable" in result["warnings"]


def test_ai_candidates_must_match_source():
    def call(*args):
        return CandidateExtraction(
            candidates=[
                ExtractedCandidate(
                    name="Invented",
                    email="fake@example.com",
                    notice_days="7 days",
                    source_section=1,
                    evidence="Asha asha@example.com 7 days",
                )
            ]
        )

    rows = parse_upload(b"Asha asha@example.com 7 days", "resume.txt", True, call)
    assert rows[0]["errors"]


def test_unsupported_binary_is_explained():
    with pytest.raises(AppError) as error:
        extract_file(b"MZbinary", "program.exe")
    assert error.value.code == "unsupported_format"
