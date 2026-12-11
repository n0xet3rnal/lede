"""Data-quality payload (S2-24): eligible + excluded == discovered; every exclusion carries a reason."""


def build(discovered, eligible, excluded, total_articles, unmapped=None, provisional=()):
    """discovered/eligible: iterables of codes; excluded: {code: reason}. Raises on a broken reconciliation."""
    d, e = set(discovered), set(eligible)
    if e & set(excluded) or e | set(excluded) != d or not all(excluded.values()):
        raise ValueError(f"quality reconciliation failed: discovered={sorted(d)} eligible={sorted(e)} excluded={excluded}")
    q = {"discovered": len(d), "eligible": len(e), "excluded": dict(sorted(excluded.items())),
         "total_articles": total_articles, "provisional": list(provisional)}
    if unmapped:
        q["unmapped_share"] = unmapped["share"]
        q["top_unmapped"] = unmapped["top"]
    return q


def quality_step(ctx):
    x = ctx.extra
    excluded = {**ctx.net.excluded, **{c: "fetch_error" for c in x.get("errors", ())}}
    q = build(x["discovered"], ctx.net.units, excluded, x["total_articles"], x.get("unmapped"))
    return [("quality", q)]
