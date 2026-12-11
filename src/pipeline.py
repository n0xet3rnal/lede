"""Ordered steps. Extension = append a function to a list (design 4.9).
STEPS_ON_COUNTRY: step(ctx, code, df, country) -> [(event_type, payload)]
STEPS_ON_DONE:    step(ctx) -> [(event_type, payload)]"""
from . import analysis as an
from . import quality
from .analysis import breadth as br, leadlag as ll, windows as win


class Ctx:
    def __init__(self, index, seed, max_volume):
        self.net = an.Network(index=index, seed=seed)
        self.lead = ll.LeadNet(seed=seed)
        self.max_volume = max_volume or 1.0
        self.extra = {}  # run_job fills: discovered, total_articles, errors, unmapped

    def rel(self, volume):
        """Relative node size 0..16 (UI size = 10 + 8*sqrt(v))."""
        return round(16 * volume / self.max_volume, 3)


def analysis_step(ctx, code, df, country):
    r = an.add_country(ctx.net, code, df)
    if r["excluded"]:
        return [("excluded", {"code": code, "reason": r["excluded"]})]
    ev = [("node", {"code": code, "name": country.name, "volume": ctx.rel(country.volume),
                    "articles": country.volume, "spikes": [d.date().isoformat() for d in r["spikes"]]})]
    ev += [("edge", {"a": a, "b": b, "weight": w}) for a, b, w in r["new_edges"]]
    ev.append(("community", {"assignment": r["communities"]}))
    return ev


def final_communities_step(ctx):
    return [("community", {"assignment": ctx.net.communities, "outliers": an.outliers(ctx.net)})]


def lead_step(ctx, code, df, country):
    if code not in ctx.net.units:  # excluded
        return []
    others = {c: u for c, u in ctx.net.units.items() if c != code}
    new = ll.add_country(ctx.lead, code, ctx.net.units[code], others)
    return [("lead", {"a": a, "b": b, "lag": lag, "weight": w}) for a, b, lag, w in new]


def agenda_step(ctx):
    return [("agenda", {"ranking": ll.ranking(ctx.lead)})]


def _breadth(ctx):
    share = br.breadth([ctx.net.z[c] for c in sorted(ctx.net.z)])
    iso = [d.date().isoformat() for d in ctx.net.index]
    return share, [{"date": iso[i], "share": round(float(share[i]), 4)} for i in range(len(share)) if share[i] == share[i]]


def breadth_step(ctx, code, df, country):
    if code not in ctx.net.units:
        return []
    return [("breadth", {"series": _breadth(ctx)[1], "provisional": True})]


def breadth_final_step(ctx):
    share, series = _breadth(ctx)
    return [("breadth", {"series": series, "provisional": False,
                         "global_days": [ctx.net.index[i].date().isoformat() for i in br.global_days(share)]})]


def window_step(ctx):
    return [("window", w) for w in win.windows(ctx.net)]


STEPS_ON_COUNTRY = [analysis_step, lead_step, breadth_step]
STEPS_ON_DONE = [final_communities_step, agenda_step, breadth_final_step, window_step, quality.quality_step]  # quality last
