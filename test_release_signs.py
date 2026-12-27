"""Cycle 3 signed-number controls."""
import unittest
import facts
F=[{"label":"EUR/USD","value":1.0842,"change":"+0.31%"},{"label":"USD/JPY","value":157.2,"change":"+0.57%"},{"label":"Nasdaq-100","value":21000.5,"change":"-1.24%"},{"label":"10-year Treasury yield","value":4.17,"change":"-4.2 bp"},
{"label":"Fed decision: Cut 25 bp","value":11.0,"change":None},{"label":"High yield spread","value":2.81,"change":"-3.5 bp"},{"label":"Upper limit","value":3.75,"change":None}]
A=facts.allowed_numbers(["US trade deficit of $70.3 billion in November","Apple shares slide 2.6% after downgrade"],F)
GOOD="""The dollar fell 0.31% against the euro.|The yen weakened 0.57% against the dollar.|The Fed delivered a 25-basis-point cut.|Markets see an 11% chance that the Fed lowers rates by 25 basis points.|A $70.3 billion US trade deficit.|The US trade deficit widened to $70.3 billion.|The Nasdaq-100 fell as much as 1.24%.|The Nasdaq-100 fell just 1.24%.|The Nasdaq-100 closed 1.24% weaker.|Losses of 1.24% in the Nasdaq-100.|Apple dropped 2.6%.|The spread tightened by 3.5 bp.|The 10-year yield fell 4.2 basis points to 4.17%.""".split("|")
BAD="""The policy rate is -3.75%.|The 10-year yield fell 3.75%.|The Nasdaq-100 rose 1.24%.|The Nasdaq-100 gained 1.24%.|The yield is minus 4.17%.|The dollar fell 0.44% against the euro.""".split("|")

class SignedStatements(unittest.TestCase):
    def test_signed_changes_and_levels(self):
        for text in GOOD:
            self.assertFalse(facts.check_numbers({"overview":text}, A), text)
        for text in BAD:
            self.assertTrue(facts.check_numbers({"overview":text}, A), text)
