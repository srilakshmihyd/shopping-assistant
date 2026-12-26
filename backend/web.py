"""For calling other services. Loading the security certificates is slow,
so we do it once here and not again for every call."""

import httpx

CERTIFICATES = httpx.create_ssl_context()


def web_client(timeout):
    return httpx.AsyncClient(timeout=timeout, verify=CERTIFICATES)
