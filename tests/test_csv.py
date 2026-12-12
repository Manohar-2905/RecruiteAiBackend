import pytest

from app.csv_imports import MAX_BYTES, notice_days, parse_csv
from app.errors import AppError


def test_normalizes_without_losing_original():
    rows = parse_csv(b"Name,Email,Notice Days\n  Asha , ASHA@example.com ,2 weeks\n")
    assert rows[0]["original"]["name"] == "  Asha "
    assert rows[0]["cleaned"]["email"] == "asha@example.com"
    assert rows[0]["cleaned"]["notice_days"] == 14
    assert rows[0]["errors"] == []


def test_all_duplicate_emails_are_flagged():
    rows = parse_csv(b"name,email\nA,a@example.com\nB,A@example.com\n")
    assert all("Duplicate email within upload" in row["errors"] for row in rows)


@pytest.mark.parametrize(
    "value",
    [
        b"name,email,email\nA,a@example.com,b@example.com",
        b"",
        b"\x00binary",
    ],
)
def test_malformed_csv_rejected(value):
    with pytest.raises(AppError) as exc:
        parse_csv(value)
    assert exc.value.status == 422


def test_bad_rows_preserved_for_review():
    rows = parse_csv(b"name,email,notice_days\nA,invalid,sometime\nB,b@example.com,immediate\n")
    assert rows[0]["errors"]
    assert not rows[1]["errors"]


def test_upload_limit():
    with pytest.raises(AppError) as exc:
        parse_csv(b"x" * (MAX_BYTES + 1))
    assert exc.value.status == 413


@pytest.mark.parametrize("value", ["next month", "1.5 weeks", "-3", "tomorrow"])
def test_notice_does_not_guess(value):
    with pytest.raises(ValueError):
        notice_days(value)


def test_stage_aliases_and_unknown_stages():
    rows = parse_csv(
        b"name,email,stage,job_id\nA,a@example.com,shortlisted,00000000-0000-0000-0000-000000000001\nB,b@example.com,magical,00000000-0000-0000-0000-000000000001\n"
    )
    assert rows[0]["cleaned"]["stage"] == "screening"
    assert rows[1]["errors"]


def test_stage_without_job_is_not_silently_discarded():
    assert parse_csv(b"name,email,stage\nA,a@example.com,joined\n")[0]["errors"]


def test_bad_width_is_quarantined_without_losing_good_rows():
    data = "name,email\n" + "\n".join(
        f"Person {i},person{i}@example.com" + (",extra" if i == 100 else "") for i in range(1, 181)
    )
    rows = parse_csv(data.encode())
    assert len(rows) == 180
    assert rows[99]["row"] == 101 and rows[99]["errors"]
    assert rows[99]["original"]["extra_column_1"] == "extra"
    assert sum(not row["errors"] for row in rows) == 179


def test_broken_quoting_keeps_previous_rows_and_source():
    rows = parse_csv(b'name,email\nA,a@example.com\n"B,b@example.com')
    assert len(rows) == 2 and not rows[0]["errors"]
    assert rows[1]["errors"] and "unparsed" in rows[1]["original"]


def test_quoted_multiline_csv_is_valid():
    rows = parse_csv(b'name,email,skills\nA,a@example.com,"Python, SQL\nand React"\n')
    assert not rows[0]["errors"]
    assert "React" in rows[0]["cleaned"]["skills"]
