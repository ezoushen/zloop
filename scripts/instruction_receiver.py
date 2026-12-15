"""Paired receiver channel only. The host owns TLS configuration and the resource lock."""
from contextlib import closing
from hashlib import sha256
from http.client import HTTPSConnection
import re
import ssl

import rfc8785

from instruction_adapter import dispatch
from instruction_v2 import parse, require


class ProofDenied(ValueError):
    """A paired endpoint explicitly declined this proof lookup."""


def receiver(host, context, server_pin):
    """Use a pre-paired mTLS client context. Never follow redirects or retry consume."""
    require(context.minimum_version >= ssl.TLSVersion.TLSv1_3, 'TLS 1.3 required')
    require(context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname, 'unverified TLS context')

    def call(rid, operation, body=None):
        require(re.fullmatch('[0-9a-f]{64}', rid), 'invalid request id')
        require((operation, body is None) in {('proof', True), ('receipt', True), ('consume', False), ('outcome', False)},
                'invalid receiver operation')
        with closing(HTTPSConnection(host, 9443, context=context, timeout=4)) as conn:
            conn.connect()
            require(sha256(conn.sock.getpeercert(binary_form=True)).hexdigest() == server_pin, 'server pin mismatch')
            conn.request('GET' if body is None else 'POST', f'/instructions/v2/{rid}/{operation}',
                         None if body is None else rfc8785.dumps(body),
                         {'Host': f'{host}:9443', 'Content-Type': 'application/json', 'Connection': 'close'})
            with conn.getresponse() as reply:
                if operation == 'proof' and reply.status == 403:
                    raise ProofDenied('proof denied')
                headers = {k.lower(): v for k, v in reply.getheaders()}
                require(len(headers) == len(reply.getheaders()) and reply.status == 200 and
                        headers['content-type'] == 'application/json' and
                        not {'transfer-encoding', 'content-encoding', 'location'} & headers.keys(), 'receiver denied')
                size = int(headers['content-length'])
                require(0 < size <= 1048576, 'invalid response length')
                raw = reply.read()
                require(len(raw) == size, 'incomplete receiver response')
                return raw

    return call


def receive(rid, call, path, pairing, current_plan, execute):
    """A request id is a lookup hint. Only authenticated proof and a fresh receipt allow dispatch."""
    raw = call(rid, 'proof')
    require(parse(raw)['approval']['requestId'] == rid, 'wrong request id')
    return dispatch(path, raw, pairing, current_plan, lambda query: call(rid, 'consume', query), execute,
                    outcome=lambda body: call(rid, 'outcome', body))
