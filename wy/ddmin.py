"""Delta debugging: shrink a failing set of changes to the ones that matter.

From "Simplifying and Isolating Failure-Inducing Input" (Zeller and Hildebrandt,
2002). This file knows nothing about files or packages. It works on any list.
"""


def split(items, n):
    """Cut a list into n parts whose sizes differ by at most one."""
    parts, start = [], 0
    for i in range(n):
        end = start + (len(items) - start) // (n - i)
        parts.append(items[start:end])
        start = end
    return parts


def ddmin(items, fails):
    """Return a smaller list for which fails(list) is still True.

    The result is "1-minimal": remove any single item and it no longer fails.
    fails(items) must be True to begin with.
    """
    n = 2
    while len(items) >= 2:
        parts = split(items, n)

        # 1. Does one part fail by itself? Keep it and throw the rest away.
        part = next((p for p in parts if fails(p)), None)
        if part is not None:
            items, n = part, 2
            continue

        # 2. Can one part be thrown away? (With 2 parts, step 1 already asked.)
        if n > 2:
            rests = ([x for p in parts if p is not gone for x in p] for gone in parts)
            rest = next((r for r in rests if fails(r)), None)
            if rest is not None:
                items, n = rest, n - 1
                continue

        # 3. Neither worked. Cut finer, or stop if every part is a single item.
        if n == len(items):
            break
        n = min(2 * n, len(items))
    return items
