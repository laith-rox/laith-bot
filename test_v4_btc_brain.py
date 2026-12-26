"""Offline tests for the seven-condition BTC decision brain."""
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
        # A deliberately non-triggering trend must never qualify on score alone.
        result=evaluate_seven_conditions("BUY",h1,h4,m15,m5,[100.]*21+[100.],100,True)
        self.assertFalse(result["eligible"])
        self.assertEqual(len(result["checks"]),7)

    def test_quality_gate_is_non_bypassable(self):
        h1=bars(60,100,1); h4=bars(240,100,1); m15=bars(15,100,1); m5=bars(5,100,1)
        result=evaluate_seven_conditions("BUY",h1,h4,m15,m5,[100.]*21+[150.],100,False)
        self.assertFalse(result["eligible"])
        self.assertFalse(result["checks"][6])

    def test_unknown_direction_never_qualifies(self):
        result=evaluate_seven_conditions("WAIT",[],[],[],[],None,100,True)
        self.assertFalse(result["eligible"])
        self.assertEqual(result["score"],0)

if __name__=="__main__":
    unittest.main()
