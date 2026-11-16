"""Minimal images and Windows must not depend on an operating-system IANA DB."""
from zoneinfo import TZPATH,ZoneInfo,reset_tzpath

from harness.data.sources import temporal_timezone


def test_timezone_validation_and_dst_work_without_os_zoneinfo():
    from datetime import datetime,timedelta
    try:
        reset_tzpath(())
        ZoneInfo.clear_cache()
        assert temporal_timezone('UTC')=='UTC'
        assert temporal_timezone('Europe/Paris')=='Europe/Paris'
        paris=ZoneInfo('Europe/Paris')
        assert datetime(2025,3,30,0,tzinfo=paris).utcoffset()==timedelta(hours=1)
        assert datetime(2025,3,31,0,tzinfo=paris).utcoffset()==timedelta(hours=2)
    finally:
        reset_tzpath(TZPATH)
        ZoneInfo.clear_cache()
