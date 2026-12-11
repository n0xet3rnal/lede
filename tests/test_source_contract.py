"""Source contract suite. Add a source to SOURCES to run it here (S1-02)."""
import pandas as pd
import pytest

from src.fake import START, FakeSource
from src.types import Country, Span

pytestmark = pytest.mark.stage1

def _bigquery():
    import tempfile
    from src.bigquery_source import BigQuerySource
    from tests.test_bigquery_source import FakeBQ
    return BigQuerySource(FakeBQ(), usage_path=tempfile.mkdtemp() + "/u.json")


SOURCES = {"fake": lambda: FakeSource(), "bigquery": _bigquery}
SPAN = Span(START.replace(year=START.year + 1), START.replace(year=START.year + 2))


@pytest.fixture(params=list(SOURCES))
def source(request):
    return SOURCES[request.param]()


def test_discover_returns_countries(source):
    """S1-02: discover returns non-empty list[Country], unique codes, volume-ordered."""
    cs = source.discover("q", SPAN)
    assert cs and all(isinstance(c, Country) and c.code and c.name for c in cs)
    assert len({c.code for c in cs}) == len(cs)
    vols = [c.volume for c in cs]
    assert vols == sorted(vols, reverse=True)


def test_series_frame_rules(source):
    """S1-01/S1-02: columns, unique sorted UTC-midnight dates, no NaN, count>=0, total>=count, within span."""
    for c in source.discover("q", SPAN)[:5]:
        df = source.series("q", c.code, SPAN)
        assert list(df.columns) == ["date", "count", "total"]
        d = df["date"]
        assert pd.api.types.is_datetime64_any_dtype(d)
        assert d.dt.tz is None or str(d.dt.tz) == "UTC"
        assert (d == d.dt.normalize()).all()
        assert d.is_unique and d.is_monotonic_increasing
        assert not df.isna().any().any()
        assert (df["count"] >= 0).all() and (df["total"] >= df["count"]).all()
        dn = d.dt.tz_localize(None) if d.dt.tz is not None else d
        assert dn.min() >= pd.Timestamp(SPAN.start) and dn.max() <= pd.Timestamp(SPAN.end)


def test_series_deterministic(source):
    """S1-02: repeated calls return equal frames."""
    c = source.discover("q", SPAN)[0].code
    assert source.series("q", c, SPAN).equals(source.series("q", c, SPAN))
