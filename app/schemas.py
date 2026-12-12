from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

Stage = Literal["applied", "screening", "interview", "offer", "hired", "rejected"]
Role = Literal["admin", "manager", "recruiter", "viewer"]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Login(Input):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)
    email: EmailStr
    password: str = Field(min_length=1, max_length=1024)


class Register(Input):
    organization: str = Field(min_length=1, max_length=160)
    name: str = Field(min_length=1, max_length=160)
    email: EmailStr
    password: str = Field(min_length=12, max_length=1024)


class InterviewRound(Input):
    name: str = Field(min_length=1, max_length=100)
    type: str = Field(min_length=1, max_length=100)


class JobInput(Input):
    rounds: list[InterviewRound] = Field(default_factory=list, max_length=20)
    title: str = Field(min_length=1, max_length=160)
    department: str = Field(default="", max_length=160)
    location: str = Field(default="", max_length=160)
    description: str = Field(default="", max_length=20000)
    status: Literal["open", "paused", "closed"] = "open"


class JobUpdate(JobInput):
    expected_version: int = Field(ge=1)


class CandidateInput(Input):
    name: str = Field(min_length=1, max_length=160)
    email: EmailStr
    phone: str = Field(default="", max_length=40)
    skills: str = Field(default="", max_length=10000)
    notice_days: int = Field(default=0, ge=0, le=730)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        return value.casefold()


class CandidateUpdate(CandidateInput):
    expected_version: int = Field(ge=1)


class VersionInput(Input):
    expected_version: int = Field(ge=1)


class ApplicationInput(Input):
    job_id: str = Field(min_length=36, max_length=36)
    candidate_id: str = Field(min_length=36, max_length=36)


class StageInput(VersionInput):
    stage: Stage


class AssignmentsInput(Input):
    user_ids: list[str] = Field(max_length=100)


class ProposalInput(Input):
    action_type: Literal["stage_move", "candidate_update", "candidate_delete"] = "stage_move"
    application_id: str | None = Field(default=None, min_length=36, max_length=36)
    candidate_id: str | None = Field(default=None, min_length=36, max_length=36)
    expected_version: int = Field(ge=1)
    target_stage: Stage | None = None
    name: str | None = Field(default=None, min_length=1, max_length=160)
    email: EmailStr | None = None
    phone: str | None = Field(default=None, max_length=40)
    skills: str | None = Field(default=None, max_length=10000)
    notice_days: int | None = Field(default=None, ge=0, le=730)


class TeamInput(Input):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)
    email: EmailStr
    name: str = Field(min_length=1, max_length=160)
    password: str = Field(min_length=12, max_length=1024)
    role: Role = "recruiter"


class PasswordInput(Input):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)
    current_password: str = Field(min_length=1, max_length=1024)
    new_password: str = Field(min_length=12, max_length=1024)
