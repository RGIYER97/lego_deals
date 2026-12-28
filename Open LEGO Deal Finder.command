#!/bin/zsh
set -e
cd "${0:A:h}"
exec .venv/bin/python -m streamlit run app.py --server.headless=false --server.address=127.0.0.1 --server.port=8517 --browser.serverAddress=127.0.0.1
