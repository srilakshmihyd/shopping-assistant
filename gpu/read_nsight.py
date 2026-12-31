"""Takes the important numbers out of an Nsight recording.

    nsys export --type sqlite -o record.sqlite record.nsys-rep
    python read_nsight.py record.sqlite
"""

import re
import sqlite3
import sys
from collections import defaultdict

GROUPS = [  # what a GPU calculation is for, by its name
    ("experts (the 4-bit part)", r"moe|gemm.*mxfp4|marlin|expert"),
    ("attention", r"flash|attention|rotary|reshape_and_cache"),
    ("choosing the next word", r"sort|topk|softmax|multinomial|sampl|cumsum|scatter|gather|argmax|random"),
    ("matrix (gemm, other)", r"gemm|cublas|gemv"),
]

for path in sys.argv[1:]:
    db = sqlite3.connect(path)
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    kernels = db.execute("SELECT k.start, k.end, s.value FROM CUPTI_ACTIVITY_KIND_KERNEL k JOIN StringIds s ON s.id = k.demangledName ORDER BY k.start").fetchall()
    copies = db.execute("SELECT start, end FROM CUPTI_ACTIVITY_KIND_MEMCPY").fetchall() if "CUPTI_ACTIVITY_KIND_MEMCPY" in tables else []
    work = sorted([(a, b) for a, b, _ in kernels] + copies)
    begin, end = work[0][0], max(b for _, b in work)
    busy, gaps, until = 0, [], begin
    for a, b in work:
        if a > until:
            gaps.append(a - until)
        busy += max(0, b - max(a, until))
        until = max(until, b)
    time = defaultdict(int)
    names = defaultdict(lambda: [0, 0])
    for a, b, name in kernels:
        group = next((label for label, pattern in GROUPS if re.search(pattern, name, re.I)), "small things")
        time[group] += b - a
        names[name[:110]][0] += b - a
        names[name[:110]][1] += 1
    whole = end - begin
    print(f"=== {path}: {whole / 1e9:.2f} s, {len(kernels)} calculations")
    print(f"GPU calculating {busy / whole:.0%}, GPU waiting {1 - busy / whole:.0%}")
    big = [g for g in gaps if g > 200_000]
    print(f"waits longer than 0.2 ms: {len(big)}, together {sum(big) / whole:.0%} of the time, middle {sorted(big)[len(big) // 2] / 1e6 if big else 0:.2f} ms. Short waits: {(sum(gaps) - sum(big)) / whole:.0%}")
    total = sum(time.values())
    print("GPU time: " + ", ".join(f"{label} {t / total:.0%}" for label, t in sorted(time.items(), key=lambda x: -x[1])))
    for name, (t, n) in sorted(names.items(), key=lambda x: -x[1][0])[:9]:
        print(f"   {t / total:5.1%}  {n:6} times, {t / n / 1000:7.1f} us each  {name}")
