"""Multilingual IPO glossary builder (English, Hindi, Gujarati) per Section 6.4."""

from __future__ import annotations

from typing import Any

from .base import utc_now_iso


def build_glossary_payload() -> dict[str, Any]:
    terms = [
        {
            "id": "gmp",
            "term": {"en": "GMP (Grey Market Premium)", "hi": "जीएमपी (ग्रे मार्केट प्रीमियम)", "gu": "જીએમપી (ગ્રે માર્કેટ પ્રીમિયમ)"},
            "definition": {
                "en": "Unofficial price premium above the issue price traded before listing. Not regulated by SEBI and not a guarantee.",
                "hi": "लिस्टिंग से पहले इश्यू प्राइस के ऊपर अनौपचारिक प्रीमियम। यह SEBI द्वारा विनियमित नहीं है और कोई गारंटी नहीं है।",
                "gu": "લિસ્ટિંગ પહેલાં ઇશ્યૂ પ્રાઇસ ઉપરનું બિનસત્તાવાર પ્રીમિયમ. તે SEBI દ્વારા નિયંત્રિત નથી અને કોઈ ગેરંટી નથી.",
            },
            "official": False,
        },
        {
            "id": "anchor_investor",
            "term": {"en": "Anchor Investor", "hi": "एंकर निवेशक", "gu": "એન્કર રોકાણકાર"},
            "definition": {
                "en": "Qualified institutional buyers who are allotted shares one day before the IPO opens to the public.",
                "hi": "योग्य संस्थागत खरीदार जिन्हें पब्लिक के लिए IPO खुलने से एक दिन पहले शेयर आवंटित किए जाते हैं।",
                "gu": "લાયક સંસ્થાકીય ખરીદદારો જેમને જાહેર જનતા માટે IPO ખુલવાના એક દિવસ પહેલાં શેર ફાળવવામાં આવે છે.",
            },
            "official": True,
        },
        {
            "id": "lot",
            "term": {"en": "Lot", "hi": "लॉट", "gu": "લોટ"},
            "definition": {
                "en": "Minimum fixed number of shares you must apply for in an IPO.",
                "hi": "IPO में आवेदन करने के लिए शेयरों की न्यूनतम निश्चित संख्या।",
                "gu": "IPO માં અરજી કરવા માટે શેરની લઘુત્તમ નિશ્ચિત સંખ્યા.",
            },
            "official": True,
        },
        {
            "id": "retail",
            "term": {"en": "Retail (RII)", "hi": "रिटेल (खुदरा निवेशक)", "gu": "રિટેલ (છૂટક રોકાણકાર)"},
            "definition": {
                "en": "Individual investors applying for up to ₹2,00,000 in a mainboard IPO.",
                "hi": "मेनबोर्ड IPO में ₹2,00,000 तक का आवेदन करने वाले व्यक्तिगत निवेशक।",
                "gu": "મેઇનબોર્ડ IPO માં ₹2,00,000 સુધીની અરજી કરનારા વ્યક્તિગત રોકાણકારો.",
            },
            "official": True,
        },
        {
            "id": "snii",
            "term": {"en": "sNII (Small NII)", "hi": "sNII (छोटा गैर-संस्थागत निवेशक)", "gu": "sNII (નાના બિન-સંસ્થાકીય રોકાણકાર)"},
            "definition": {
                "en": "Non-Institutional Investor bidding between ₹2,00,000 and ₹10,00,000.",
                "hi": "₹2,00,000 से ₹10,00,000 के बीच बोली लगाने वाले गैर-संस्थागत निवेशक।",
                "gu": "₹2,00,000 થી ₹10,00,000 વચ્ચે બોલી લગાવતા બિન-સંસ્થાકીય રોકાણકાર.",
            },
            "official": True,
        },
        {
            "id": "bnii",
            "term": {"en": "bNII (Big NII)", "hi": "bNII (बड़ा गैर-संस्थागत निवेशक)", "gu": "bNII (મોટા બિન-સંસ્થાકીય રોકાણકાર)"},
            "definition": {
                "en": "Non-Institutional Investor bidding above ₹10,00,000.",
                "hi": "₹10,00,000 से अधिक की बोली लगाने वाले गैर-संस्थागत निवेशक।",
                "gu": "₹10,00,000 થી વધુની બોલી લગાવતા બિન-સંસ્થાકીય રોકાણકાર.",
            },
            "official": True,
        },
        {
            "id": "subscription",
            "term": {"en": "Subscription", "hi": "सब्सक्रिप्शन", "gu": "સબસ્ક્રિપ્શન"},
            "definition": {
                "en": "How many times the available shares have been bid for (e.g. 10x means 10 times demand).",
                "hi": "उपलब्ध शेयरों के लिए कितनी बार बोली लगाई गई है (जैसे 10x का अर्थ 10 गुना मांग)।",
                "gu": "ઉપલબ્ધ શેર માટે કેટલા ગણી બોલી લાગી છે (દા.ત. 10x એટલે 10 ગણી માંગ).",
            },
            "official": True,
        },
        {
            "id": "basis_of_allotment",
            "term": {"en": "Basis of Allotment", "hi": "आवंटन का आधार", "gu": "ફાળવણીનો આધાર"},
            "definition": {
                "en": "Official document published by the registrar/exchange showing how shares were allotted across categories.",
                "hi": "रजिस्ट्रार/एक्सचेंज द्वारा प्रकाशित आधिकारिक दस्तावेज़ जो दिखाता है कि श्रेणियों में शेयर कैसे आवंटित हुए।",
                "gu": "રજિસ્ટ્રાર/એક્સચેન્જ દ્વારા પ્રકાશિત સત્તાવાર દસ્તાવેજ જે દર્શાવે છે કે શેર કેવી રીતે ફાળવાયા.",
            },
            "official": True,
        },
        {
            "id": "cutoff_price",
            "term": {"en": "Cut-off Price", "hi": "कट-ऑफ प्राइस", "gu": "કટ-ઓફ પ્રાઇસ"},
            "definition": {
                "en": "Final issue price discovered through book building. Retail investors can tick Cut-off to accept the final price.",
                "hi": "बुक बिल्डिंग से तय अंतिम इश्यू मूल्य। खुदरा निवेशक अंतिम मूल्य स्वीकार करने के लिए कट-ऑफ चुन सकते हैं।",
                "gu": "બુક બિલ્ડિંગ દ્વારા નક્કી થતો અંતિમ ઇશ્યૂ ભાવ. રિટેલ રોકાણકારો અંતિમ ભાવ સ્વીકારવા કટ-ઓફ પસંદ કરી શકે છે.",
            },
            "official": True,
        },
        {
            "id": "upi_mandate",
            "term": {"en": "UPI Mandate", "hi": "यूपीआई मैंडेट", "gu": "UPI મેન્ડેટ"},
            "definition": {
                "en": "Blocking funds in your bank account via UPI app for IPO application; money is debited only if shares are allotted.",
                "hi": "IPO आवेदन के लिए UPI ऐप से बैंक खाते में राशि ब्लॉक करना; शेयर आवंटित होने पर ही पैसा कटता है।",
                "gu": "IPO અરજી માટે UPI એપ દ્વારા બેંક ખાતામાં રકમ બ્લોક કરવી; શેર ફાળવાય તો જ પૈસા કપાય છે.",
            },
            "official": True,
        },
        {
            "id": "refund",
            "term": {"en": "Refund / Unblock", "hi": "रिफंड / अनब्लॉक", "gu": "રિફંડ / અનબ્લોક"},
            "definition": {
                "en": "Release of blocked ASBA/UPI funds in your bank account when shares are not allotted.",
                "hi": "शेयर आवंटित न होने पर बैंक खाते में ब्लॉक की गई ASBA/UPI राशि का अनब्लॉक होना।",
                "gu": "શેર ફાળવવામાં ન આવે ત્યારે બેંક ખાતામાં બ્લોક કરેલી ASBA/UPI રકમ છૂટી થવી.",
            },
            "official": True,
        },
        {
            "id": "listing",
            "term": {"en": "Listing", "hi": "लिस्टिंग", "gu": "લિસ્ટિંગ"},
            "definition": {
                "en": "The day IPO shares begin trading on NSE/BSE stock exchanges.",
                "hi": "वह दिन जब IPO शेयर NSE/BSE स्टॉक एक्सचेंजों पर ट्रेड होना शुरू होते हैं।",
                "gu": "જે દિવસે IPO શેર NSE/BSE સ્ટોક એક્સચેન્જ પર ટ્રેડિંગ શરૂ કરે છે.",
            },
            "official": True,
        },
        {
            "id": "sme_ipo",
            "term": {"en": "SME IPO", "hi": "एसएमई आईपीओ", "gu": "SME IPO"},
            "definition": {
                "en": "IPO of a small or medium enterprise listed on NSE Emerge or BSE SME, with higher minimum lot sizes.",
                "hi": "NSE Emerge या BSE SME पर सूचीबद्ध छोटे या मध्यम उद्यम का IPO, जिसमें न्यूनतम लॉट आकार बड़ा होता है।",
                "gu": "NSE Emerge અથવા BSE SME પર લિસ્ટ થતા નાના કે મધ્યમ ઉદ્યોગનો IPO, જેમાં લઘુત્તમ લોટ સાઇઝ મોટી હોય છે.",
            },
            "official": True,
        },
        {
            "id": "rhp",
            "term": {"en": "RHP (Red Herring Prospectus)", "hi": "RHP (रेड हेरिंग प्रॉस्पेक्टस)", "gu": "RHP (રેડ હેરિંગ પ્રોસ્પેક્ટસ)"},
            "definition": {
                "en": "Official offer document filed with ROC/SEBI containing company financials, risks, and issue details.",
                "hi": "ROC/SEBI के पास दाखिल आधिकारिक दस्तावेज़ जिसमें कंपनी के वित्तीय आंकड़े, जोखिम और इश्यू विवरण होते हैं।",
                "gu": "ROC/SEBI પાસે દાખલ કરાયેલ સત્તાવાર દસ્તાવેજ જેમાં કંપનીના નાણાકીય આંકડા, જોખમો અને ઇશ્યૂ વિગતો હોય છે.",
            },
            "official": True,
        },
    ]
    return {
        "schema_version": 1,
        "generated_at": utc_now_iso(),
        "terms": terms,
    }


def validate_glossary_payload(data: Any) -> list[str]:
    if not isinstance(data, dict) or not isinstance(data.get("terms"), list) or len(data["terms"]) < 14:
        return ["glossary must contain at least 14 terms"]
    errors: list[str] = []
    for t in data["terms"]:
        for lang in ("en", "hi", "gu"):
            if not t.get("term", {}).get(lang) or not t.get("definition", {}).get(lang):
                errors.append(f"Glossary term {t.get('id')} missing {lang} text")
    return errors
