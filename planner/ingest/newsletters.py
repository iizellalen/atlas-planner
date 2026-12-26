"""Newsletter detection, shared by the tech brief (and later the trading digest / jobs tab).

A newsletter is stored like any mail (`email_item`) with triage="newsletter" and a `category`
(tech | trading | jobs | other). It never shows on the Mail tab, the Desk or in `atlas feed`.
Detection: list / bulk headers and mailing-service markers first, then sender / subject words.
Senders the user corrected (setting `newsletter_senders`: address -> category or "not") always win.
"""

from __future__ import annotations

import email.message
import re

CATEGORIES = ("tech", "trading", "jobs", "other")
SCHOOL_DOMAINS = ("insa-lyon.fr",)  # school lists carry List-Id too: never auto-hidden (a correction still works)
# Newsletter platforms only. SendGrid / Mailjet / Brevo / customer.io / HubSpot also send account mail
# (Prolific, job alerts, "verify your…"), and List-Unsubscribe alone is on almost every platform mail.
ESP = re.compile(r"substack|beehiiv|mailchimp|mcsv\.net|mcdlv|convertkit|ckespa|ghost\.io|buttondown|"
                 r"mailerlite|klaviyo|campaign-monitor|createsend", re.I)
WORDS = re.compile(r"newsletter|digest", re.I)  # narrow on purpose: "weekly meeting" from a friend must stay mail
CAT_WORDS = {
    "jobs": r"\bjobs?\b|career|internship|\bstages?\b|recrut|hiring|welcome to the jungle|indeed|glassdoor|trackr|"
            r"job ?alert|offres? d['’]emploi|offres? de stage|alternance|insight (?:week|day)|spring (?:week|insight)|"
            r"discovery (?:week|day)|jobteaser|talent community|graduate program",
    "trading": r"trading|market|stocks?|finance|invest|bloomberg|\bfx\b|crypto|wall street|hedge|quant|bourse|earnings|"
               r"\bfed\b|\becb\b|\bbce\b|\bcpi\b|s&p|nasdaq|\bcac\b|\bbonds?\b|yields?|macro|morning brief|market wrap",
    "tech": r"\btech|\bai\b|\bllm|code|coding|developer|\bdev\b|software|tldr|hacker|bytes|engineering|github|"
            r"programming|startup|\bml\b|machine learning|data|cloud|verge|wired|ars technica|python|rust",
}


def has_list_headers(msg: email.message.Message) -> int:
    """Bulk mail by its headers (read from the mail already downloaded with BODY.PEEK).
    2 = a list / newsletter platform, 1 = only an unsubscribe link (weak: platforms add it to account mail), 0 = none."""
    if msg.get("List-Id"):
        return 2
    if (msg.get("Precedence") or "").strip().lower() in ("bulk", "list"):
        return 2
    marks = " ".join(str(msg.get(h) or "") for h in ("X-Mailer", "X-Campaign", "X-Campaign-Id",
                                                     "X-Report-Abuse", "Return-Path"))
    if ESP.search(marks):
        return 2
    return 1 if msg.get("List-Unsubscribe") else 0


def guess_category(sender: str, subject: str) -> str:
    text = f"{sender} {subject}"
    return next((c for c, rx in CAT_WORDS.items() if re.search(rx, text, re.I)), "other")


def classify(overrides: dict, addr: str, sender: str, subject: str, list_headers: int) -> str:
    """The newsletter category, or "" for a normal mail. `addr` = the lowercase sender address."""
    if addr in overrides:
        return "" if overrides[addr] == "not" else overrides[addr]
    if addr.endswith(SCHOOL_DOMAINS):
        return ""
    if list_headers >= 2 or WORDS.search(f"{sender} {subject}"):
        return guess_category(sender, subject)
    if list_headers == 1:  # unsubscribe link only: a newsletter only when it's clearly jobs / tech / markets
        cat = guess_category(sender, subject)
        return "" if cat == "other" else cat
    return ""
