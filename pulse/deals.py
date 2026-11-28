"""Deal detection: sort headlines into announced/completed deals vs. reported talks and rumours (unconfirmed)."""
import re

# what a deal is about
DEAL = re.compile(
    r"\b(acquir(?:e|es|ed|ing)|acquisition|mergers?|merg(?:e|es|ed|ing)|buyout|takeover|to buy|buys|bought|"
    r"agree(?:s|d)? to (?:buy|acquire|sell|supply|merge|invest)|deals?|agreements?|partnerships?|partners? with|"
    r"teams? up|joint venture|JV|stakes?|offtakes?|contracts?|awarded|licens(?:e|es|ing) (?:deal|agreement)|"
    r"invests?|investment in|funding round|raises? \$|IPO|spin-?offs?|divest(?:s|ed|iture|ment)?|sale of|"
    r"tie-?ups?|alliances?|memorandum of understanding|MOU|MoU|bids?|tender offer|combination|"
    r"collab(?:oration)?s?|collaborates?|tie-?ins?|crossovers?|sponsor(?:s|ship|ships|ed)?|co-?branded|brand deal|"
    r"licensing|merch(?:andise)? (?:line|deal|collection)|promotion with|teams? with|joins? forces|consortium|co-?develop(?:s|ment)?|"
    r"selects?|selected by|letter of intent|LOI|definitive agreement|to combine|SPAC|strategic investment|integrates? with|"
    r"signs? (?:a|an|deal|agreement|pact|MOU|MoU|contract|letter)|signed (?:a|an|deal|agreement|pact|MOU|MoU|contract)|"
    r"inks?|seals? (?:a|deal|agreement))\b", re.I)

# language that says it has NOT happened yet
TALK = re.compile(
    r"\b(in talks|talks (?:to|with|over|on|about)|held talks|weigh(?:s|ing)?(?! on)|prepar(?:es|ing) (?:a |an )?(?:bid|offer|deal|investment|\$)|set to (?:buy|acquire|merge)|consider(?:s|ing)|explor(?:e|es|ing)|"
    r"mull(?:s|ing)?|eyes|eyeing|nears?|nearing|close to|people familiar|sources say|reportedly|rumou?r(?:s|ed)?|"
    r"could (?:buy|bid|acquire|merge|sell)|potential (?:deal|bid|merger|acquisition|sale|buyer)|approach(?:ed|es)?|"
    r"sale process|seek(?:s|ing)? (?:a )?buyer|strategic (?:review|alternatives|options)|shortlist|preliminary|"
    r"non-binding|exclusive talks|plans? to (?:buy|acquire|sell|merge|list)|may (?:buy|sell|bid|merge)|"
    r"in discussions|discuss(?:es|ing)? (?:a )?(?:deal|merger|tie-up))\b", re.I)

# headlines that use deal words but aren't company deals
NOISE = re.compile(r"\b(deal(?:s)? of the (?:day|week)|black friday|best deals|stocks? to buy|buy the dip|"
                   r"should you buy|price target|upgrade|downgrade|shares (?:rise|fall|jump|slide|drop) as investors|here's why|i'm buying|opinion|"
                   r"stocks? (?:tumble|fall|slide|drop|rise|rally|sink|slump|surge)|futures (?:fall|rise|slip)|"
                   # science / insider-trading uses of deal words
                   r"shares? acquired|acquired through|data acquisition|signal acquisition|image acquisition|selective acquisition|"
                   r"acquisition (?:function|policy|time|rate|strategy for qubits)|Form 4|insider (?:sells?|sales?|buys?|selling|buying)|"
                   r"proposes selling|sells? \d[\d,]* shares|buys? \d[\d,]* shares|class action|lawsuit|investors? (?:with|who) )\b", re.I)

DEAL_FORMS = {"425", "S-4", "F-4"}
DEAL_ITEMS = ("material agreement", "acquisition/disposition completed", "agreement terminated")


def classify(title: str) -> str | None:
    """'deal' (announced/done), 'talk' (unconfirmed / in the works) or None."""
    if not title or NOISE.search(title) or not DEAL.search(title):
        return None
    return "talk" if TALK.search(title) else "deal"


def split(stories: list[dict]) -> tuple[list[dict], list[dict]]:
    deals, talks = [], []
    for s in stories:
        k = classify(s.get("title", ""))
        if k == "deal":
            deals.append(s)
        elif k == "talk":
            talks.append(s)
    return deals, talks


def deal_filings(filings: list[dict]) -> list[dict]:
    return [f for f in filings if f.get("form") in DEAL_FORMS
            or any(i in (f.get("description") or "") for i in DEAL_ITEMS)]


# what kind of deal (for the partnerships / mergers tracker); first match wins
_TYPE = [
    ("ma", re.compile(r"\b(acquir(?:e|es|ed|ing)|acquisition|mergers?|merg(?:e|es|ed|ing)|buyout|takeover|to buy|buys|bought|"
                      r"tender offer|business combination|to combine|all-stock|all-cash|divest(?:s|ed|iture|ment)?|spin-?offs?|"
                      r"sale of|sells? (?:its|unit|division|stake)|take[- ]private|go[- ]private)\b", re.I)),
    ("partner", re.compile(r"\b(partnerships?|partners? with|partnering|collab(?:oration)?s?|collaborates?|teams? (?:up|with)|"
                           r"alliances?|joint venture|JV|consortium|joins? forces|memorandum of understanding|MOU|MoU|"
                           r"co-?develop(?:s|ment)?|integrates? with|licens(?:e|es|ing)|tie-?ups?|strategic agreement)\b", re.I)),
    ("contract", re.compile(r"\b(contracts?|awarded|awards?|selects?|selected by|order|offtakes?|supply agreement|"
                            r"task order|DARPA|Pentagon|Department of (?:Defense|Energy|War)|DoD|DOE|NASA|government deal)\b", re.I)),
    ("funding", re.compile(r"\b(funding|raises?|raised|Series [A-H]|seed round|IPO|listing|lists on|SPAC|financing|"
                           r"private placement|investment in|invests?|valuation|stakes?)\b", re.I)),
]


def deal_type(title: str) -> str:
    """'ma', 'partner', 'contract', 'funding' or 'other'."""
    for key, rx in _TYPE:
        if rx.search(title or ""):
            return key
    return "other"
