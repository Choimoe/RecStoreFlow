import logging
import os
from contextlib import contextmanager

import requests
from fastapi import HTTPException

from shared import telemetry
from shared.http import call
from shared.settings import CONTROL


def parameter_address(idc=None):
    return call(f"{CONTROL}/resolve/parameter?idc={idc or telemetry.IDC}")["address"]


@contextmanager
def allocate(idc=None, **spec):
    address = parameter_address(idc)
    session = call(address + "/allocate", dict(owner=os.getpid(), **spec))
    failed = True
    try:
        yield dict(session, address=address)
        failed = False
    finally:
        try:
            call(address + "/release", {"token": session["token"], "failed": failed})
        except HTTPException:
            logging.exception("PS release failed")


def active_sessions():
    try:
        address = parameter_address()
        result = requests.get(address + "/sessions", timeout=0.5)
        result.raise_for_status()
        return {r["token"] for r in result.json() if r["healthy"]}
    except (requests.RequestException, HTTPException):
        return set()
