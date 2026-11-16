"""Calendar contracts shared by simulation, generation and presentation.

A new monthly world starts on the first day of a calendar month. A monthly turn
covers that whole month and reports its last day. Legacy worlds retain their
original daily clock, including the original start_date + turn convention.
"""
from calendar import monthrange
from datetime import date, timedelta


def as_date(value):
    return value if isinstance(value,date) else date.fromisoformat(str(value)[:10])


def month_start(value, offset=0):
    value=as_date(value)
    index=value.year*12+value.month-1+offset
    year,month=divmod(index,12)
    return date(year,month+1,1)


def normalize_start(value, time_step):
    value=as_date(value)
    if time_step not in ('day','month'):
        raise ValueError('time_step doit être day ou month')
    return month_start(value) if time_step=='month' else value


def period_metadata(start_date, turn, time_step='day'):
    if time_step not in ('day','month'):
        raise ValueError('time_step doit être day ou month')
    start=as_date(start_date)
    if turn<0:
        raise ValueError('Le numéro de tour doit être positif ou nul')
    if turn==0:
        return {'time_step':time_step,'period_start':None,'period_end':None,'period_label':None}
    if time_step=='month':
        beginning=month_start(start,turn-1)
        ending=date(beginning.year,beginning.month,monthrange(beginning.year,beginning.month)[1])
        label=beginning.strftime('%Y-%m')
    else:
        beginning=ending=start+timedelta(days=turn)
        label=beginning.isoformat()
    return {'time_step':time_step,'period_start':beginning.isoformat(),'period_end':ending.isoformat(),'period_label':label}


def reporting_date(start_date, turn, time_step='day'):
    if turn==0:
        return normalize_start(start_date,time_step).isoformat()
    return period_metadata(start_date,turn,time_step)['period_end']


def turn_for_date(start_date, business_date, time_step='day'):
    start=as_date(start_date);business=as_date(business_date)
    if time_step=='month':
        return (business.year-start.year)*12+business.month-start.month+1
    if time_step=='day':
        return (business-start).days
    raise ValueError('time_step doit être day ou month')
