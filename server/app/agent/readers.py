"""Typed readers: what value does a short piece of the user's text state?

Pure functions, no database and no LLM. The frame check uses them to verify
each value the LLM claims against the quote it gave ("is this quote in the
user's message, and does it state this value?").

The rule for every pattern here: it may confirm a value or trigger a question.
It never adds a value on its own and never switches a check off. A reader that
misses a phrasing costs one extra question, never a wrong group.
"""
import re
import unicodedata


NUMBER_WORDS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve".split())}
ORDINALS = {w: i for i, w in enumerate("first second third fourth fifth sixth seventh eighth".split(), 1)}
ROMAN = {"i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5, "vi": 6, "vii": 7, "viii": 8}
SEM_WORDS = {"sem", "sems", "semester", "semesters"}
RANGE_WORDS = {"to", "-", "through", "till", "until", "upto"}
LIST_WORDS = {"and", "or", "&"}
GRADES = ["O", "A+", "A", "B+", "B", "C", "P", "F"]           # best to worst
GRADE_WORDS = {"grade", "grades"}
GRADE_VERBS = {"got", "get", "gets", "getting", "scored", "score", "scoring", "secured", "with", "earned"}
AT_LEAST = {("or", "above"), ("and", "above"), ("or", "better"), ("or", "higher"), ("and", "higher"),
            ("and", "better")}
AT_MOST = {("or", "below"), ("and", "below"), ("or", "lower"), ("or", "worse")}
MONTH_RE = (r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?"
            r"|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b[\s,'-]*((?:19|20)\d{2}|\d{2})\b")


def clean(name):
    """Names as compared everywhere: upper case, '&' as AND, punctuation as spaces."""
    name = (name or "").upper().replace("&", " AND ")
    name = re.sub(r"[^A-Z0-9 ]+", " ", name)
    return re.sub(r"\s+", " ", name).strip()


def norm(text):
    """How quotes are compared: NFKC, lower case, straight apostrophes, punctuation as spaces."""
    text = unicodedata.normalize("NFKC", text or "").lower().replace("’", "'").replace("‘", "'")
    text = re.sub(r"'s\b", "", text)                      # BPIT's -> bpit
    text = re.sub(r"\.(?!\d)", " ", text)                 # keep 8.5, drop full stops
    return " ".join(re.sub(r"[^a-z0-9.'%+]+", " ", text).split())     # '+' kept: 'A+' is not 'a'


def found_in(quote, sources):
    """The quote appears, whole words, in one of the sources."""
    q = norm(quote).replace("'", "").strip()             # apostrophes ignored: '23 batch == 23 batch
    return bool(q) and any(f" {q} " in f" {norm(s).replace(chr(39), '')} " for s in sources)


def small_number(tok):
    """'2', '2nd', 'two', 'second', 'ii' -> 2."""
    m = re.fullmatch(r"(\d{1,2})(st|nd|rd|th)?", tok)
    if m:
        return int(m.group(1))
    return NUMBER_WORDS.get(tok) or ORDINALS.get(tok) or ROMAN.get(tok)


def ordinal_number(tok):
    """Only ordinal forms, for a number BEFORE 'semester' ('second semester'); '2 semesters' is a count."""
    m = re.fullmatch(r"(\d{1,2})(st|nd|rd|th)", tok)
    return int(m.group(1)) if m else ORDINALS.get(tok) or ROMAN.get(tok)


def semesters_in(text):
    """Semester numbers written next to a 'sem' word: 'semester 2', 'sem II', 'second semester',
    '3rd sem', 'semesters 1 to 3', 'sem 1-3', 'semesters 1, 2 and 4', 'from semester 1 to semester 2'."""
    toks = re.findall(r"[a-z0-9]+|-", unicodedata.normalize("NFKC", text or "").lower())
    found = set()
    for i, tok in enumerate(toks):
        if tok not in SEM_WORDS:
            continue
        j = i - 1                                         # before: "first and second semesters"
        while j >= 0 and (ordinal_number(toks[j]) or toks[j] in LIST_WORDS):
            if ordinal_number(toks[j]):
                found.add(ordinal_number(toks[j]))
            j -= 1
        j, prev, in_range = i + 1, None, False           # after: numbers, lists, ranges
        if j < len(toks) and toks[j] == "-":              # "semester-2"
            j += 1
        between = j < len(toks) and toks[j] == "between"  # "semesters between 1 and 4"
        if j < len(toks) and toks[j] in ("from", "between", "no", "nos", "number"):   # "every semester from 1 to 4"
            j += 1
        while j < len(toks):
            t, v = toks[j], small_number(toks[j])
            if v is not None and 1 <= v <= 12:
                found.update(range(prev, v + 1) if in_range and prev and prev <= v else [v])
                prev, in_range = v, False
            elif (t in RANGE_WORDS or (between and t == "and")) and prev is not None:
                in_range = True
            elif not ((t in LIST_WORDS and prev is not None) or (t in SEM_WORDS and in_range)):
                break
            j += 1
    return found


def without_exams(text):
    """The text with exam sessions ('Dec 2023', "June '24") blanked out: their year isn't a batch."""
    return re.sub(MONTH_RE, " ", unicodedata.normalize("NFKC", text or "").lower().replace("’", "'"))


def years_in(text):
    """Batch years a short text states: '2023', '2023-27', "'23", '23 batch'."""
    low = norm(without_exams(text))
    years = set(re.findall(r"\b(?:19|20)\d{2}\b", low)) | {"20" + y for y in re.findall(r"'(\d{2})\b", low)}
    if "batch" in low.split():
        years |= {"20" + y for y in re.findall(r"(?<![\d.'])\b(\d{2})\b(?!\.\d)", low)}
    return years


def grades_in(text):
    """Grade letters a short text states. A single letter counts next to 'grade(s)' ('O grade'), before
    'or above' / 'or below', as a CAPITAL letter after got / scored / an / with ('got an O', 'scored
    a B'), or in a list with one that counts ('grades O and A+'). 'A+' / 'B+' count anywhere.
    'A+ or above' is O and A+, 'below B' is C, P and F. ('got a back paper' states no grade.)"""
    text = re.sub(r"\b([abAB])\s*(?:plus|PLUS|Plus)\b", r"\1+", unicodedata.normalize("NFKC", text or ""))
    cased = re.findall(r"[A-Za-z]\+|[A-Za-z]+|,", text)
    toks = [t.lower() for t in cased]

    def letter(t):
        return t.upper() if t.upper() in GRADES else None

    ctx = [False] * len(toks)
    for i, t in enumerate(toks):
        prev, prev2 = (toks[i - 1] if i else ""), (toks[i - 2] if i > 1 else "")
        after_verb = prev in GRADE_VERBS | {"an"} or (prev == "a" and prev2 in GRADE_VERBS)
        if letter(t) and ("+" in t or prev in GRADE_WORDS
                          or (i + 1 < len(toks) and toks[i + 1] in GRADE_WORDS)
                          or tuple(toks[i + 1:i + 3]) in AT_LEAST | AT_MOST
                          or (after_verb and cased[i].isupper())):
            ctx[i] = True
    for _ in range(2):                                    # spread along lists: 'grades O, A+ and A'
        for i, t in enumerate(toks):
            if letter(t) and not ctx[i]:
                for j in (i - 2, i + 2):
                    if 0 <= j < len(toks) and ctx[j] and toks[(i + j) // 2] in LIST_WORDS | {","}:
                        ctx[i] = True
    found = set()
    for i, t in enumerate(toks):
        if not ctx[i]:
            continue
        g = GRADES.index(letter(t))
        after, before = tuple(toks[i + 1:i + 3]), toks[i - 1] if i else ""
        before2 = tuple(toks[max(i - 2, 0):i])
        if after in AT_LEAST:
            found.update(GRADES[:g + 1])
        elif after in AT_MOST:
            found.update(GRADES[g:])
        elif before in ("above",) or before2 in (("better", "than"), ("higher", "than")):
            found.update(GRADES[:g])
        elif before in ("below",) or before2 in (("worse", "than"), ("lower", "than"), ("less", "than")):
            found.update(GRADES[g + 1:])
        else:
            found.add(letter(t))
    return found


def exams_in(text):
    """Exam sessions a short text states, as 'DEC 2023': 'December 2023', 'Dec, 2023', "dec '23"."""
    low = unicodedata.normalize("NFKC", text or "").lower().replace("’", "'")
    return {f"{m[:3].upper()} {y if len(y) == 4 else '20' + y}" for m, y in re.findall(MONTH_RE, low)}


def exam_types_in(text):
    low = norm(text)
    found = set()
    if re.search(r"\bre\s?-?\s?appear\w*", low):
        found.add("REAPPEAR")
    if re.search(r"\bregular\b", low):
        found.add("REGULAR")
    return found


READERS = {"grades": grades_in, "exams": exams_in, "exam_types": exam_types_in}


def numbers_in(text):
    low = norm(text)
    return {float(x) for x in re.findall(r"\d+(?:\.\d+)?", low)} | \
           {float(NUMBER_WORDS[w]) for w in low.split() if w in NUMBER_WORDS}


def squash(name):
    """clean() + dotted short forms joined: 'G.T.B.I.T.' -> 'GTBIT'."""
    return re.sub(r"\b([A-Z0-9]) (?=[A-Z0-9]\b)", r"\1", clean(name))


def name_in(value, quote):
    return f" {squash(value)} " in f" {squash(quote)} "
