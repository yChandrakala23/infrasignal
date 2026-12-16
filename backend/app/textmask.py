"""Mask personal identifiers in free text before it is stored or shown.

Citizen complaint text is public on the source portal but sometimes carries a phone number or e-mail address. Those are replaced
with a placeholder; the rest of the text is left exactly as written. Returns the masked text and how many items were masked."""
import re

_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
# Indian mobile / landline numbers written with or without +91, spaces, dots or dashes; also any run of 10+ digits.
_PHONE = re.compile(r"(?<![\w.])(?:\+?91[\s\-.]?)?(?:\(?0?\d{2,5}\)?[\s\-.]?)?\d{3,5}[\s\-.]?\d{4,6}(?!\w)|\d{10,}")


def mask_pii(text):
    if not text:
        return text, 0
    n = 0

    def sub(placeholder):
        def f(m):
            nonlocal n
            digits = re.sub(r"\D", "", m.group(0))
            if placeholder == "[phone]" and len(digits) < 10:
                return m.group(0)            # a short number (house, pincode, ward number) is not a phone number
            n += 1
            return placeholder
        return f
    out = _EMAIL.sub(sub("[email]"), text)
    out = _PHONE.sub(sub("[phone]"), out)
    return out, n
