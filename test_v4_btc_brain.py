"""Offline tests for the eight-condition BTC decision brain."""
import unittest
from datetime import datetime, timedelta, timezone
from market import Bar
from v4_btc_brain import evaluate_seven_conditions

UTC=timezone.utc

def bars(minutes, count, trend=1):
    start=datetime(2026,12,1,tzinfo=UTC)
    out=[]
    for i in range(count):
        p=100000 + trend*i*100
        out.append(Bar(start+timedelta(minutes=minutes*i),p,p+30,p-20,p+trend*20,minutes))
    return out

class SevenConditionBrainTests(unittest.TestCase):
    def test_requires_direction_structure_trigger_and_quality(self):
        h1=bars(60,100,1); h4=bars(240,100,1); m15=bars(15,100,1); m5=bars(5,100,1)
        # Even with otherwise aligned trend context, an unconfirmed M15 candle
        # remains a hard veto.
        last=m15[-1]
        m15[-1]=Bar(last.start, last.open+10, last.open+20, last.open-100, last.open-50, 15)
        result=evaluate_seven_conditions("BUY",h1,h4,m15,m5,[100.]*21+[100.],100,True)
        self.assertFalse(result["eligible"])
        self.assertFalse(result["checks"][5])
        self.assertEqual(len(result["checks"]),8)

    def test_m15_and_trend_remain_hard_gates_but_trigger_is_flexible(self):
        h1=bars(60,100,1); h4=bars(240,100,1); m15=bars(15,100,1); m5=bars(5,100,1)
        last=m15[-1]
        m15[-1]=Bar(last.start, last.open, last.open+160, last.open-20, last.open+140, 15)
        result=evaluate_seven_conditions("BUY",h1,h4,m15,m5,[100.]*21+[150.],100,True)
        self.assertTrue(result["checks"][5])
        self.assertTrue(result["details"]["trigger_ok"])
        self.assertGreaterEqual(result["score"],4)

    def test_quality_gate_is_non_bypassable(self):
        h1=bars(60,100,1); h4=bars(240,100,1); m15=bars(15,100,1); m5=bars(5,100,1)
        result=evaluate_seven_conditions("BUY",h1,h4,m15,m5,[100.]*21+[150.],100,False)
        self.assertFalse(result["eligible"])
        self.assertFalse(result["checks"][7])

    def test_completed_m15_candle_confirmation_is_required(self):
        h1=bars(60,100,1); h4=bars(240,100,1); m15=bars(15,100,1); m5=bars(5,100,1)
        # Strong bullish M15 close near its high passes the standalone candle check.
        last=m15[-1]
        m15[-1]=Bar(last.start, last.open, last.open+160, last.open-20, last.open+140, 15)
        result=evaluate_seven_conditions("BUY",h1,h4,m15,m5,[100.]*21+[150.],100,True)
        self.assertTrue(result["checks"][5])
        self.assertTrue(result["details"]["m15_candle_confirm"])

    def test_opposite_or_weak_m15_candle_fails_confirmation(self):
        h1=bars(60,100,1); h4=bars(240,100,1); m15=bars(15,100,1); m5=bars(5,100,1)
        last=m15[-1]
        m15[-1]=Bar(last.start, last.open+10, last.open+20, last.open-100, last.open-50, 15)
        result=evaluate_seven_conditions("BUY",h1,h4,m15,m5,[100.]*21+[150.],100,True)
        self.assertFalse(result["checks"][5])
        self.assertFalse(result["details"]["m15_candle_confirm"])

    def test_unknown_direction_never_qualifies(self):
        result=evaluate_seven_conditions("WAIT",[],[],[],[],None,100,True)
        self.assertFalse(result["eligible"])
        self.assertEqual(result["score"],0)
        self.assertEqual(len(result["checks"]),8)

if __name__=="__main__":
    unittest.main()
