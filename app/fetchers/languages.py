"""Detect the languages a job posting *requires* from its description (detection only).

detect_languages(text) -> 'English' | 'English, German (fluent)' | 'English, French, German (C1)' ...

English always comes first (postings are English by the time we get here). Other languages are
listed only when the text states them as a requirement: a proficiency cue (fluent, native,
business-level, proficient, excellent command of, working knowledge of, C1, Deutschkenntnisse,
fließend Deutsch, verhandlungssicher, '... is a must', 'required' ...) must sit in the same
clause, close to the language name. 'Nice to have' / 'is a plus' / 'not required' mentions are
ignored, as are adjective uses such as 'German market' or 'French GAAP'.
"""
import re

# canonical name -> regex alternatives (English + German names)
_LANGS = {
    "German": r"german|deutsch(?:e|en|er)?|deutschkenntnisse",
    "French": r"french|franz[öo]sisch(?:e|en)?|fran[cç]ais",
    "Spanish": r"spanish|spanisch(?:e|en)?|castilian|espa[ñn]ol",
    "Italian": r"italian|italienisch(?:e|en)?|italiano",
    "Dutch": r"dutch|niederl[äa]ndisch(?:e|en)?|flemish|nederlands",
    "Portuguese": r"portuguese|portugiesisch(?:e|en)?",
    "Swedish": r"swedish|schwedisch(?:e|en)?",
    "Danish": r"danish|d[äa]nisch(?:e|en)?",
    "Norwegian": r"norwegian|norwegisch(?:e|en)?",
    "Finnish": r"finnish|finnisch(?:e|en)?",
    "Polish": r"polish|polnisch(?:e|en)?",
    "Czech": r"czech|tschechisch(?:e|en)?",
    "Slovak": r"slovak|slowakisch(?:e|en)?",
    "Hungarian": r"hungarian|ungarisch(?:e|en)?",
    "Romanian": r"romanian|rum[äa]nisch(?:e|en)?",
    "Greek": r"greek|griechisch(?:e|en)?",
    "Bulgarian": r"bulgarian",
    "Croatian": r"croatian",
    "Slovenian": r"slovenian|slovene",
    "Estonian": r"estonian",
    "Latvian": r"latvian",
    "Lithuanian": r"lithuanian",
    "Turkish": r"turkish|t[üu]rkisch(?:e|en)?",
    "Russian": r"russian|russisch(?:e|en)?",
    "Ukrainian": r"ukrainian",
    "Arabic": r"arabic|arabisch(?:e|en)?",
    "Hebrew": r"hebrew",
    "Chinese": r"mandarin|chinese|cantonese|chinesisch(?:e|en)?",
    "Japanese": r"japanese|japanisch(?:e|en)?",
    "Korean": r"korean",
    "Hindi": r"hindi",
    "Nordic language": r"(?:a |one )?(?:nordic|scandinavian) languages?",
}
_ENGLISH = r"english|englisch(?:e|en)?|anglais"

_LANG_RE = re.compile(r"(?<![\w-])(" + "|".join(f"(?P<L{i}>{p})" for i, p in enumerate(_LANGS.values())) + r")(?![\w])", re.I)
_LANG_NAMES = list(_LANGS)

# a language word followed by one of these is an adjective ('German market'), not a requirement
_ADJ_NOUN = re.compile(
    r"^[\s-]*(?:speaking\s+)?(?:market|markets|clients?|customers?|entit(?:y|ies)|subsidiar\w*|gaap|law|legal|tax|"
    r"company|companies|region|office|offices|team|teams|startups?|ecosystem|portfolio|vc|private equity|"
    r"accounting|hgb|business(?:es)?\b(?!\s*(?:level|fluent|fluency|proficien))|operations|mittelstand|"
    r"sme|smes|investors?|funds?|banks?|government|regulat\w*|context|environment|landscape|insurance|"
    r"retail|consumers?|universit\w*|holidays?|cuisine|food|wine|riviera|alps|stock|speakers? network)\b", re.I)

# proficiency / requirement cues -> qualifier ('' = required but no level stated)
_CUES = [
    (r"native(?:[- ]level|[- ]like)?|mother[- ]tongue|muttersprach\w*|first language", "native"),
    (r"\bc2\b", "C2"),
    (r"\bc1\b", "C1"),
    (r"\bb2\b", "B2"),
    (r"business[- ](?:level|fluent|fluency|proficien\w*)|business\s+(?:german|french|dutch|english|spanish|italian)|"
     r"verhandlungssicher\w*|professional working proficiency|full professional proficiency", "business-level"),
    (r"fluen(?:t|cy|tly)|flie(?:ß|ss)end\w*|courant", "fluent"),
    (r"proficien(?:t|cy)", "proficient"),
    (r"excellent (?:command|knowledge|skills|written|verbal|spoken|oral)|exzellente|"
     r"sehr gute\w*|outstanding (?:command|knowledge)|perfect (?:command|knowledge)|strong (?:command|written|verbal|spoken)", "excellent"),
    (r"working knowledge|good (?:command|knowledge)|gute\w* (?:deutsch|englisch|kenntnisse)|solid (?:command|knowledge)|"
     r"conversational", "working knowledge"),
    (r"kenntnisse|is a must|are a must|a must\b|must[- ]have|must (?:be able to )?speak|must have|required|"
     r"requirement|mandatory|essential|necessary|need to speak|speak(?:s|ing)? (?:and write )?|"
     r"written and (?:spoken|verbal|oral)|(?:spoken|verbal|oral) and written|in wort und schrift|"
     r"skills in|ability to (?:speak|communicate|work)|communicate (?:effectively )?in|language skills|sprachkenntnisse|"
     r"command of|knowledge of|level of|beherrsch\w*", ""),
]
_CUE_RE = [(re.compile(p, re.I), q) for p, q in _CUES]
_OPTIONAL = re.compile(
    r"\b(plus|nice[- ]to[- ]have|advantage\w*|advantageous|bonus|preferred|preferable|desirable|desired|beneficial|"
    r"benefit|helpful|asset|ideally|von vorteil|w[üu]nschenswert|optional|not (?:required|necessary|needed|a must|mandatory)|"
    r"no (?:german|french|dutch|need)|isn'?t required|don'?t need|do not need|without (?:german|french|dutch))\b", re.I)
_QUAL_RANK = {"native": 7, "C2": 6, "C1": 5, "business-level": 4, "fluent": 4, "B2": 3, "excellent": 3,
              "proficient": 3, "working knowledge": 1, "": 0}


def _clauses(text: str):
    t = re.sub(r"<[^>]+>", " ", text or "")
    for part in re.split(r"(?<=[.!?;])\s+|[\n•·▪●■]+|\s+[–-]\s+(?=[A-Z])", t):
        part = part.strip()
        if part:
            yield part


def detect_languages(text: str) -> str:
    found = {}  # language -> qualifier
    order = []
    for clause in _clauses(text):
        for m in _LANG_RE.finditer(clause):
            name = next(_LANG_NAMES[i] for i in range(len(_LANG_NAMES)) if m.group(f"L{i}"))
            after = clause[m.end():m.end() + 40]
            if _ADJ_NOUN.match(after) and not re.match(r"[\s-]*speaking\b(?!\s+(?:market|region|countr))", after, re.I):
                continue
            lo, hi = max(0, m.start() - 90), min(len(clause), m.end() + 90)
            window = clause[lo:hi]
            opt = _OPTIONAL.search(window)
            # 'German is a plus' / 'French would be an advantage': not required, unless a hard cue
            # ('fluent', 'must' ...) sits nearer this language than the optional word does
            if opt and not _hard_cue_closer(window, m.start() - lo, opt.start()):
                continue
            qual = None
            for rx, q in _CUE_RE:
                if rx.search(window):
                    if qual is None or _QUAL_RANK[q] > _QUAL_RANK[qual]:
                        qual = q
            if qual is None:
                continue
            if name not in found:
                order.append(name)
                found[name] = qual
            elif _QUAL_RANK[qual] > _QUAL_RANK[found[name]]:
                found[name] = qual
    if "Nordic language" in found and {"Swedish", "Danish", "Norwegian", "Finnish"} & set(found):
        order.remove("Nordic language")  # 'Danish or another Nordic language' -> Danish
    parts = ["English"]
    for name in order:
        q = found[name]
        parts.append(f"{name} ({q})" if q else name)
    return ", ".join(parts)


def _hard_cue_closer(window: str, lang_pos: int, opt_pos: int) -> bool:
    """True if the optional word ('plus', 'advantage', 'ideally' ...) does not apply to this language.

    Optional word after the language: it applies unless a requirement cue sits in between
    ('Fluent German required, French a plus' -> German required, French optional).
    Optional word before the language ('Ideally fluent German', 'Nice to have: Dutch'): applies
    when it is close (40 chars)."""
    if opt_pos < lang_pos:
        return lang_pos - opt_pos > 40
    between = window[lang_pos:opt_pos]
    return any(rx.search(between) for rx, _ in _CUE_RE)
