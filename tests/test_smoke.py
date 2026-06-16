"""冒烟测试：验证 pytest + 依赖可用。"""


def test_pytest_runs():
    assert 1 + 1 == 2


def test_httpx_importable():
    import httpx

    assert httpx.__version__


def test_fastapi_importable():
    import fastapi

    assert fastapi.__version__
