# Contributing

Thank you for your help. Bug reports, fixes, documentation and tests on macOS or Linux are welcome. You can write in English or in French.

## Before you start

- For a small fix, open a pull request.
- For a new backend, a new command or a new dependency, open an issue first.

## Set up

```bash
git clone https://github.com/toaaxi/aion-crawler.git
cd aion-crawler
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS or Linux: source .venv/bin/activate
python -m pip install -e ".[crawlee,test]"
python -m pytest -q -m "not network"
```

The tests run without the Internet. The test marked `network` reads https://example.com. Run it with `python -m pytest -q -m network`.

## Rules for a pull request

1. The offline tests are green, and a new behavior has its test.
2. No change weakens the ethics rules: robots.txt, pace, honest User-Agent, no CAPTCHA solving, no login, no evasion. Such a change is declined, even as an option.
3. No key, token or personal data in the code, the tests or the logs.
4. Everything a user can see is in English. Comments, docstrings and test names are still in French. New ones can be in English.

## License of your contribution

The project uses Apache-2.0. As section 5 of the license says, a contribution that you submit is under the same license.
