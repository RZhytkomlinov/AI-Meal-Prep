from typing import Literal

from pydantic import BaseModel


class RunRequest(BaseModel):
    session_id: str
    request_text: str


class ResumeDecision(BaseModel):
    action: Literal["approve", "edit"]
    edited_list: dict | None = None


class ResumeRequest(BaseModel):
    session_id: str
    decision: ResumeDecision
