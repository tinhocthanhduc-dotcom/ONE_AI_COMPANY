"""The shop's real profit after marketplace fees over HTTP (ONE-171; DATA-CONTRACT §114). Admin+ only, read-only."""
from datetime import date

import biz_metrics
import cases_api
import kpis
import profit
from fastapi import APIRouter, HTTPException, Request

router = APIRouter(prefix="/org/profit")


def access(role):
    def mark(fn):
        fn.required_role = role
        return fn
    return mark


@router.get("")
@access("admin")
def get_profit(request: Request, month: str = ""):
    with cases_api._tx(request.state.session["organization_id"]) as c:
        if month:
            try:
                start = kpis.parse_month(month)
            except kpis.KpiError:
                raise HTTPException(422, "Invalid month") from None
        else:
            today = kpis.today_in(biz_metrics._timezone(c))
            start = date(today.year, today.month, 1)
        stop = date(start.year + (start.month == 12), start.month % 12 + 1, 1)
        body = profit.report(c, start, stop)
        body["month"] = start.strftime("%Y-%m")
        return body
