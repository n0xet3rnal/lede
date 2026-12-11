"""Rolling-window networks (design 5, S2-22/23). Pure. z is past-only, so slicing the full-history z leaks nothing."""
from . import Network, _louvain, edge_weight, spearman_unit

WINDOW_DAYS, STEP_DAYS = 60, 15  # design said 90/30; user spans are a few months, so finer


def window_starts(n, window=WINDOW_DAYS, step=STEP_DAYS):
    """Start offsets: floor((n-window)/step)+1 of them; none if n < window."""
    return range(0, n - window + 1, step) if n >= window else range(0)


def window_net(net, i, window=WINDOW_DAYS):
    """Edges + Louvain communities of net.z[...][i:i+window] (same rules as add_country)."""
    w = Network(index=net.index[i:i + window], seed=net.seed)
    for c in sorted(net.z):
        u = spearman_unit(net.z[c][i:i + window])
        for o, uo in w.units.items():
            a, b = sorted((c, o))
            r = edge_weight(u, uo, w.seed, a, b)
            if r is not None:
                w.edges[(a, b)] = r
        w.units[c] = u
    w.communities = _louvain(w)
    return w


def windows(net, window=WINDOW_DAYS, step=STEP_DAYS):
    """[{start,end(inclusive),edges:[[a,b,w]],assignment}] over the full span."""
    out = []
    for i in window_starts(len(net.index), window, step):
        w = window_net(net, i, window)
        out.append({"start": net.index[i].date().isoformat(), "end": net.index[i + window - 1].date().isoformat(),
                    "edges": [[a, b, r] for (a, b), r in sorted(w.edges.items())], "assignment": w.communities})
    return out
