# Benchmarks

```
python3 bench/bench.py                      50 generated projects (about a minute)
python3 bench/real.py --download            then again without --download
python3 bench/unseen.py --download          then again without --download
```

## bench.py and real.py

| Test | Cause proven | First guess right |
|---|---|---|
| 50 generated projects, each with 3 to 40 harmless changes | 50 of 50 | 3 of 50 |
| 5 real upgrades that broke Flask, Starlette, Typer, Pydantic 1 and urllib3 1 code | 5 of 5 | 4 of 5 |

I improved `wy` while looking at the five real upgrades, so they are not a fair test.

## unseen.py

15 upgrades taken from changelogs and issues. The expected answers were committed before
`wy` ran on any of them, and the table shows the first run. 14 of 15 were right.

| What broke | Cause | Source | First guess right | Proven exactly |
|---|---|---|---|---|
| passlib | bcrypt 4.3 -> 5.0 | [source](https://github.com/pypiserver/pypiserver/issues/668) | right | yes |
| docker client | requests 2.31 -> 2.32 | [source](https://github.com/docker/docker-py/issues/3256) | wrong | yes |
| fs | setuptools 81 -> 82 | [source](https://github.com/openedx/openedx-platform/issues/38068) | wrong | yes |
| expected text | Babel 2.11 -> 2.12 | [source](https://github.com/python-babel/babel/pull/951) | right | yes |
| S3 upload headers | botocore 1.35 -> 1.36 | [source](https://github.com/boto/boto3/issues/4392) | wrong | **no**, see below |
| time spans | marshmallow 3.26 -> 4.0 | [source](https://marshmallow.readthedocs.io/en/latest/changelog.html) | right | yes |
| Django dates | Django 4.2 -> 5.0 | [source](https://docs.djangoproject.com/en/5.0/releases/5.0/) | right | yes |
| login tokens | PyJWT 1.7 -> 2.8 | [source](https://pyjwt.readthedocs.io/en/stable/changelog.html) | right | yes |
| fake S3 in tests | moto 4.2 -> 5.0 | [source](https://github.com/getmoto/moto/blob/master/CHANGELOG.md) | right | yes |
| pytest-lazy-fixture | pytest 7.4 -> 8.4 | [source](https://github.com/TvoroG/pytest-lazy-fixture/issues/65) | right | yes |
| async tests | pytest-asyncio 0.26 -> 1.0 | [source](https://pytest-asyncio.readthedocs.io/en/latest/reference/changelog.html) | wrong | yes |
| code style check | flake8 6.0 -> 6.1 **and** pycodestyle 2.10 -> 2.11 | [source](https://pycodestyle.pycqa.org/en/latest/developer.html) | right | yes |
| own Pylint rule | pylint 2.17 -> 3.0 **and** astroid 2.15 -> 3.0 | [source](https://github.com/pylint-dev/astroid/blob/main/ChangeLog) | right | yes |
| test certificates | cryptography 37 -> 43 **and** pyOpenSSL 22 -> 24.2 | [source](https://github.com/pyca/cryptography/blob/main/CHANGELOG.rst) | right | yes |
| page templates | starlette 0.50 -> 1.0 **and** fastapi 0.128 -> 0.135 | [source](https://github.com/Kludex/starlette/blob/1.0.0/docs/release-notes.md) | right | yes |

The miss: botocore 1.36 sends an extra header, and `wy` proved that. It also named
s3transfer 0.11, which only has to go back because it can't run with the old botocore.

These are small tests with 7 to 13 changes, all Python packages, on one machine. The cases
are in `unseen.json` and the full output is in `unseen-first-run.txt`.
