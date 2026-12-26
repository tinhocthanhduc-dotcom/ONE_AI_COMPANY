"""Ask ONE over HTTP (ONE-228, DATA-CONTRACT §152): POST /org/ask (admin+) for the web, and POST /ext/v1/ask (app key,
scope answers.read) for the sales app, which passes the text on to the company's own directors on Zalo. Read only; the
question is neither stored nor logged (it may name a customer), and never reaches a model."""
from typing import Annotated

import ask
import biz_metrics
import connected_apps
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from tenant import TenantContext, tenant_transaction

router = APIRouter()


def access(role):
    def mark(fn):
        fn.required_role = role
        return fn
    return mark


def _engine():
    from main import engine  # imported late: main includes this router
    return engine()


class Ask(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=ask.MAX_QUESTION)


def _answer(org, question, web):
    with biz_metrics.snapshot_transaction(_engine(), TenantContext(org)) as c:
        return ask.answer(c, question, web=web)


@router.post("/org/ask")
@access("admin")
def post_ask(data: Ask, request: Request):
    return _answer(request.state.session["organization_id"], data.question, True)


def _answers_app(request: Request):
    from connected_apps_api import authenticate  # late: it loads most API modules

    return authenticate(request, "answers.read", "app-answers-ip")


async def _question(request: Request, app: Annotated[dict, Depends(_answers_app)]):
    try:
        return Ask.model_validate_json(await request.body())
    except ValidationError:
        raise HTTPException(422, "Invalid request") from None


@router.post("/ext/v1/ask")
@access("public")
def app_ask(app: Annotated[dict, Depends(_answers_app)], data: Annotated[Ask, Depends(_question)]):
    org = app["organization_id"]
    a = _answer(org, data.question, False)
    with tenant_transaction(_engine(), TenantContext(org)) as c:
        connected_apps.touch(c, app["app_id"])
    return {"understood": a["understood"], "text": ask.zalo_text(a), "suggestions": a["suggestions"]}
