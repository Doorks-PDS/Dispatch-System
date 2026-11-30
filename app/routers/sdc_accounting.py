"""Admin-only SDC Accounting Hub, spending and explicit reviewed expense entry."""
from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.services import sdc_accounting_overview, sdc_spending

router = APIRouter(prefix='/sdc/accounting', tags=['sdc-accounting'])


class ExpensePayload(BaseModel):
    data: dict


@router.get('/overview')
def accounting_overview(request: Request, period: str = 'month', month: str = '', year: str = '',
                        from_date: str = '', to_date: str = ''):
    return sdc_accounting_overview.overview(request, period=period, month=month, year=year,
                                           from_date=from_date, to_date=to_date)


@router.get('/spending')
def spending(request: Request, period: str = 'month', month: str = '', year: str = '',
             from_date: str = '', to_date: str = '', person: str = 'all', scope: str = 'all'):
    return sdc_spending.overview(request, period=period, month=month, year=year,
                                 from_date=from_date, to_date=to_date, person=person, scope=scope)


@router.post('/expenses')
def create_expense(request: Request, payload: ExpensePayload):
    return sdc_spending.save_expense(request, payload.data)


@router.patch('/expenses/{record_id}')
def update_expense(record_id: str, request: Request, payload: ExpensePayload):
    return sdc_spending.save_expense(request, payload.data, record_id)
