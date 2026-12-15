"""Independent verification of an Instruction v2 proof against receiver-owned pins."""
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from webauthn import verify_authentication_response

from instruction_v2 import ENVELOPE, challenge, decode, encode, message, parse, require, validate


def verify(envelope, pins, now, counter):
    require(ENVELOPE.is_valid(envelope), 'invalid envelope')
    item, approval = envelope['instruction'], envelope['approval']
    validate(item)
    for field in ('digest', 'nonce', 'audience', 'proposer'):
        require(item[field] == approval[field], 'approval mismatch')
    require(item['issuedAt'] <= approval['approvedAt'] <= now < item['expiresAt'], 'outside validity interval')
    require(pins['active'] is True, 'inactive pairing')
    require(approval['signerId'] == pins['signerId'], 'wrong signing key')
    for field in ('installationId', 'ownerId', 'credentialId', 'rpId', 'origin', 'audience'):
        require(approval[field] == pins[field], 'pairing mismatch')
    require(item['audience'].split(':')[3] == pins['installationId'], 'wrong installation')
    signer = Ed25519PublicKey.from_public_bytes(decode(pins['public']))
    signer.verify(decode(envelope['seal']), message('instruction/seal/v2', approval))
    cose = decode(pins['cose'])
    require(sha256(cose).hexdigest() == approval['keySha256'], 'credential mismatch')
    raw = decode(envelope['assertion'])
    require(sha256(raw).hexdigest() == approval['assertionSha256'], 'assertion mismatch')
    require(0 < len(raw) <= 16384, 'invalid assertion length')
    assertion = parse(raw)
    require(assertion['type'] == 'public-key', 'invalid credential type')
    require(assertion['id'] == assertion['rawId'] == pins['credentialId'], 'credential id mismatch')
    response = assertion['response']
    require(response.get('userHandle') in (None, pins['ownerId']), 'user mismatch')
    client = parse(decode(response['clientDataJSON']))
    expected = challenge(approval)
    require(client.get('crossOrigin') is False and 'topOrigin' not in client, 'cross-origin assertion')
    require(client['challenge'] == encode(expected), 'wrong challenge')
    result = verify_authentication_response(
        credential=assertion, expected_rp_id=pins['rpId'], expected_origin=pins['origin'],
        expected_challenge=expected, credential_public_key=cose,
        credential_current_sign_count=max(counter, pins['counter']), require_user_verification=True,
    )
    require(result.credential_id == decode(pins['credentialId']) and result.user_verified, 'UV required')
    return result.new_sign_count
