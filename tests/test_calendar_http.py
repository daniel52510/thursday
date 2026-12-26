"""The calendar talks to iCloud over TCP: HTTP/3 (UDP) hung through Docker Desktop's network (calendar_tool._TcpSession)."""
import caldav

import calendar_tool


def test_caldav_sessions_never_use_http3():
    client = caldav.DAVClient(url="https://caldav.icloud.com", username="u", password="p", timeout=10)
    assert isinstance(client.session, calendar_tool._TcpSession)
    assert client.session._disable_http3
