import datetime as dt

import pandas as pd
import pytest

from compare_nps import PARK_TIME, logged_prediction, logged_predictions


def at(*args):
    return dt.datetime(*args, tzinfo=PARK_TIME).timestamp()


@pytest.mark.parametrize("comment,expected", [
    ("GT: 1231\nNPS: 1237", (12, 37)), ("NPS 12:37", (12, 37)), ("NPS: 0951", (9, 51)),
    ("NPS: No prediction.", None), ("S based on 1037 NPS prediction", None),
    ("NPS\n: 4131", None), ("", None), (None, None)])
def test_logged_prediction(comment, expected):
    got = logged_prediction(comment, "NPS", at(2025, 7, 10, 12, 28))
    assert got == (None if expected is None else at(2025, 7, 10, *expected))


def test_winter_time_and_midnight():
    assert logged_prediction("NPS: 1003", "NPS", at(2025, 1, 9, 10, 5)) == at(2025, 1, 9, 10, 3)
    assert logged_prediction("NPS: 0002", "NPS", at(2025, 7, 9, 23, 55)) == at(2025, 7, 10, 0, 2)


def test_logged_predictions_attach_to_merged_eruption():
    eruptions = pd.DataFrame({"time": [at(2025, 7, 10, 10, 50), at(2025, 7, 10, 12, 28)]})
    raw = pd.DataFrame({"time": [str(int(at(2025, 7, 10, 12, 29)))], "comment": ["GT: 1231\nNPS: 1237"]})
    out = logged_predictions(raw, eruptions)
    assert out["target"].tolist() == [at(2025, 7, 10, 12, 28)]
    assert out["gt_at"].tolist() == [at(2025, 7, 10, 12, 31)]
