"""Synthetic Ctrip-shaped test pages. No network or saved browser data required."""
import json
from datetime import datetime, timedelta



def sample_page(route):
    reverse = route.src == "HKG"
    src, dst = ("HKG", "PEK") if reverse else ("PKX", "HKG")
    flights = []
    cards = []
    fares = [
        ("MU1001", "东方航空", "08:15", 1500),
        ("HX1002", "香港航空", "09:00", 1600),
        ("CA1003", "中国国航", "10:00", 1700),
        ("CX1004", "国泰航空", "11:00", 2200),
        ("CZ1005", "南方航空", "13:00", 1000),
    ]
    if reverse:
        fares = [
            ("UO1000", "香港快运", "22:15", 500),
            ("CZ1001", "南方航空", "08:30", 1200),
            ("CX1002", "国泰航空", "16:00", 2100),
            ("HX1003", "香港航空", "19:30", 1700),
        ]
    for flight, name, time, price in fares:
        depart = datetime.fromisoformat(f"{route.day}T{time}")
        arrive = depart + timedelta(hours=3, minutes=25)
        airport = "PKX" if reverse and flight == "CZ1001" else dst
        leg = dict(flightNo=flight, airline=dict(name=name, code=flight[:2]), stops=[],
                   dport=dict(code=src, terminal="T1" if reverse else ""),
                   aport=dict(code=airport, terminal="T1" if not reverse else ""),
                   dtime=depart.isoformat(), atime=arrive.isoformat())
        policy = dict(price=price, isContainsTax=True, currency="CNY", departDate=str(route.day),
                      returnDate="", className="经济舱", specialChannelPrice=False)
        end = arrive.strftime("%H:%M")
        flights.append(dict(isTransit=False, transitCount=0, flightItem=dict(flights=[leg]),
                            dfltnoFlgno=flight, policy=policy, price=price, showPrice=price,
                            displayClass="经济舱", cddate=time, cadate=end))
        cards.append(f'<div class="flight-item"><div class="dport-info"><b class="time">{time}</b></div>'
                     f'<div class="aport-info"><b class="time">{end}</b></div>'
                     f'<span class="price-content">¥{price}</span></div>')
    data = dict(dcode=route.src, acode=route.dst, ddate=str(route.day), triptype=1, flights=flights)
    return (f'<div class="date-item current">{route.day:%m/%d}</div>' + "".join(cards)
            + '<script>window.__INITIAL_STATE__=' + json.dumps({"listData": data}) + '</script>')
