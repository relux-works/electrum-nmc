"""Namecoin RPC and CLI commands mixin for electrum.commands.Commands."""

import asyncio
from decimal import Decimal
from typing import Optional

from .. import constants
from ..commands import (
    NotSynchronizedException,
    command,
    satoshis_or_max,
)
from ..transaction import PartialTxOutput, Transaction
from ..util import UserFacingException, bfh, to_decimal
from ..verifier import verify_tx_is_in_block
from ..wallet import Abstract_Wallet
from .names import (
    Encoding,
    OP_NAME_FIRSTUPDATE,
    OP_NAME_NEW,
    OP_NAME_UPDATE,
    build_name_commitment,
    build_name_new,
    format_name_identifier,
    name_expiration_datetime_estimate,
    name_from_str,
    name_identifier_to_scripthash,
    name_semi_expires_in,
    name_to_str,
    validate_commitment_length,
    validate_identifier_length,
    validate_salt_length,
    validate_value_length,
)
from .wallet_hooks import nmc_create_name_transaction


class NameNotResolvableError(Exception):
    pass


class NameNotFoundError(NameNotResolvableError):
    pass


class NameUnconfirmedError(NameNotFoundError):
    pass


class NameExpiredError(NameNotFoundError):
    pass


class NameSemiExpiredError(NameNotResolvableError):
    pass


class NameNeverExistedError(NameNotFoundError):
    pass


class NameAlreadyExistsError(UserFacingException):
    pass


class NamePreRegistrationNotFound(UserFacingException):
    pass


class NamePreRegistrationPendingError(UserFacingException):
    pass


class NameUpdatedTooRecentlyError(UserFacingException):
    pass


async def _allocate_destination(cmd_runner, memo: str, wallet: Abstract_Wallet) -> str:
    req = await cmd_runner.add_request(None, memo=memo, wallet=wallet)
    if isinstance(req, dict) and req.get('address'):
        return req['address']
    req = await cmd_runner.add_request(None, memo=memo, force=True, wallet=wallet)
    if isinstance(req, dict) and req.get('address'):
        return req['address']
    return wallet.get_receiving_address()


async def _ensure_header_for_height(network, height: int) -> Optional[dict]:
    from ..blockchain import CHUNK_SIZE

    header = network.blockchain().read_header(height)
    if header is None and height <= constants.net.max_checkpoint():
        locks = getattr(network, '_nmc_chunk_locks', None)
        if not isinstance(locks, dict):
            locks = {}
            network._nmc_chunk_locks = locks
        chunk_idx = height // CHUNK_SIZE
        lock = locks.setdefault(chunk_idx, asyncio.Lock())
        was_locked = lock.locked()
        async with lock:
            if was_locked:
                header = network.blockchain().read_header(height)
            if header is None:
                iface = getattr(network, 'interface', None)
                if iface is not None:
                    # If SPV/verifier is already fetching this chunk concurrently, wait for it to finish
                    req_chunks = getattr(iface, '_requested_chunks', None)
                    if isinstance(req_chunks, set) and chunk_idx in req_chunks:
                        for _ in range(200):
                            if chunk_idx not in req_chunks:
                                break
                            await asyncio.sleep(0.05)
                        header = network.blockchain().read_header(height)
                    if header is None:
                        await iface.request_chunk_below_max_checkpoint(height=height)
    async with network.bhi_lock:
        return network.blockchain().read_header(height)


_ALREADY_ACCEPTED_BROADCAST_ERRORS = (
    "already in block chain",
    "transaction already in block chain",
    "txn-already-known",
    "txn-already-in-mempool",
)

_MISSING_INPUTS_BROADCAST_ERRORS = (
    "bad-txns-inputs-missingorspent",
    "missing inputs",
    "inputs missing or spent",
)


def _build_permanent_queue_broadcast_errors():
    from .network_hooks import (
        NAME_VALIDATION_ERROR_MESSAGES,
        NAME_VALIDATION_ERROR_MESSAGES_FRIENDLY,
    )
    tokens = {
        m.lower()
        for m in NAME_VALIDATION_ERROR_MESSAGES_FRIENDLY
        if "immature" not in m.lower()
    }
    tokens.update(
        m.lower()
        for m in NAME_VALIDATION_ERROR_MESSAGES
        if m not in ("tx-firstupdate-immature", "txn-mempool-name-error")
    )
    return tuple(sorted(tokens))


_PERMANENT_QUEUE_BROADCAST_ERRORS = _build_permanent_queue_broadcast_errors()


def _is_already_accepted_broadcast_error(exc: BaseException) -> bool:
    msg = str(exc).lower()
    return any(tok in msg for tok in _ALREADY_ACCEPTED_BROADCAST_ERRORS)


def _is_permanent_queued_broadcast_error(exc: BaseException) -> bool:
    msg = str(exc).lower()
    if "tx-firstupdate-immature" in msg or "immature name_new" in msg:
        return False
    return any(tok in msg for tok in _PERMANENT_QUEUE_BROADCAST_ERRORS)


def _classify_queued_broadcast_error(wallet: Abstract_Wallet, txid: str, tx_hex: str, exc: BaseException) -> str:
    """Classify a queued broadcast failure as 'already_accepted', 'permanent', or 'transient'.

    Never drops a queued NAME_FIRSTUPDATE on 'missing inputs' unless local SPV-verified
    wallet state proves an input was already confirmed-spent by a different transaction.
    """
    if _is_already_accepted_broadcast_error(exc):
        return 'already_accepted'
    if _is_permanent_queued_broadcast_error(exc):
        return 'permanent'

    msg = str(exc).lower()
    if any(tok in msg for tok in _MISSING_INPUTS_BROADCAST_ERRORS):
        adb = getattr(wallet, 'adb', None)
        if adb is not None:
            if adb.get_tx_height(txid).conf >= 1:
                return 'already_accepted'
            try:
                from ..transaction import tx_from_any
                tx = tx_from_any(tx_hex)
                for txin in tx.inputs():
                    spender = adb.db.get_spent_outpoint(txin.prevout.txid.hex(), txin.prevout.out_idx)
                    if spender == txid:
                        return 'already_accepted'
                    if spender is not None and adb.get_tx_height(spender).conf >= 1:
                        return 'permanent'
            except Exception:
                pass
    return 'transient'


def _is_strict_int(val) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _safe_merkle_pos(merkle_info) -> int:
    if isinstance(merkle_info, dict):
        pos = merkle_info.get("pos")
        if _is_strict_int(pos) and pos >= 0:
            return pos
    return -1


def _extract_merkle_proof_fields(merkle_info):
    from ..interface import RequestCorrupted, assert_hash256_str

    if not isinstance(merkle_info, dict):
        raise RequestCorrupted(f"missing or invalid tx_merkle dict: {merkle_info!r}")
    pos = merkle_info.get("pos")
    merkle_branch = merkle_info.get("merkle")
    if not (_is_strict_int(pos) and pos >= 0):
        raise RequestCorrupted(f"invalid merkle pos: {pos!r}")
    if not isinstance(merkle_branch, list):
        raise RequestCorrupted(f"invalid merkle branch: {merkle_branch!r}")
    for item in merkle_branch:
        assert_hash256_str(item)
    return pos, merkle_branch


def _round_ts(dt) -> Optional[int]:
    return round(dt.timestamp()) if dt is not None else None


class NamecoinCommandsMixin:
    """Mixin adding all Namecoin name_* and queued-tx commands to Commands."""

    @command('wn')
    async def name_list(
        self,
        identifier=None,
        name_encoding='ascii',
        value_encoding='ascii',
        wallet: Abstract_Wallet = None,
    ):
        """List unspent name outputs in your wallet.

        arg:str:identifier:Optional filter for a specific name identifier
        arg:str:name_encoding:Encoding for name identifier ('ascii', 'utf8', or 'hex')
        arg:str:value_encoding:Encoding for name value ('ascii', 'utf8', or 'hex')
        """
        name_encoding = Encoding(name_encoding)
        value_encoding = Encoding(value_encoding)

        coins = await self.listunspent(wallet=wallet)
        result = []

        for coin in coins:
            name_op = coin.get("name_op")
            if name_op is None or "name" not in name_op:
                continue

            name_bytes = bfh(name_op["name"])
            name = name_to_str(name_bytes, name_encoding)
            value_bytes = bfh(name_op["value"])
            value = name_to_str(value_bytes, value_encoding)

            if identifier is not None and identifier != name:
                continue

            txid = coin["prevout_hash"]
            vout = coin["prevout_n"]
            address = coin["address"]
            height = coin["height"]

            is_pending = height is not None and height <= 0
            if is_pending:
                expires_in = expires_time = expired = None
                semi_expires_in = semi_expires_time = semi_expired = None
            else:
                chain = self.network.blockchain()
                expires_in, expires_time = name_expiration_datetime_estimate(height, chain)
                expired = expires_in <= 0 if expires_in is not None else None
                semi_expires_in, semi_expires_time = name_expiration_datetime_estimate(
                    height, chain, blocks_func=name_semi_expires_in
                )
                semi_expired = semi_expires_in <= 0 if semi_expires_in is not None else None

            result_item = {
                "name": name,
                "name_encoding": name_encoding.value,
                "value": value,
                "value_encoding": value_encoding.value,
                "txid": txid,
                "vout": vout,
                "address": address,
                "height": height,
                "expires_in": expires_in,
                "expires_time": _round_ts(expires_time),
                "expired": expired,
                "semi_expires_in": semi_expires_in,
                "semi_expires_time": _round_ts(semi_expires_time),
                "semi_expired": semi_expired,
                "ismine": wallet.is_mine(address),
            }
            if is_pending:
                result_item["pending"] = True
                if name_op.get("op") in ("name_firstupdate", "name_update", "name_new"):
                    result_item["op"] = name_op["op"]
            result.append(result_item)

        return result

    @command('wp')
    async def name_new(
        self,
        identifier=None,
        name_encoding='ascii',
        commitment=None,
        destination=None,
        amount=0.0,
        outputs=None,
        fee=None,
        feerate=None,
        from_addr=None,
        from_coins=None,
        change_addr=None,
        nocheck=False,
        unsigned=False,
        rbf=True,
        password=None,
        locktime=None,
        allow_existing=False,
        wallet: Abstract_Wallet = None,
    ):
        """Create a name pre-registration transaction.

        arg:str:identifier:The requested name identifier
        arg:str:name_encoding:Encoding for the name identifier ('ascii', 'utf8', or 'hex')
        arg:str:commitment:Pre-registration commitment hex (optional, alternative to identifier)
        arg:str:destination:Namecoin address, contact or alias
        arg:decimal:amount:Extra NMC amount to attach above the 0.01 NMC name lock
        arg:json:outputs:Additional currency outputs as list of [address, amount]
        arg:decimal:fee:Transaction fee (absolute, in NMC)
        arg:decimal:feerate:Transaction fee rate (in swartz/vbyte)
        arg:str:from_addr:Comma-separated source wallet addresses
        arg:str:from_coins:Comma-separated source outpoints
        arg:str:change_addr:Change address
        arg:bool:nocheck:Do not verify aliases
        arg:bool:unsigned:Do not sign transaction
        arg:bool:rbf:Signal opt-in RBF
        arg:int:locktime:Set locktime block number
        arg:bool:allow_existing:Allow pre-registering a name that is already registered
        """
        if outputs is None:
            outputs = []
        self.nocheck = nocheck
        name_encoding = Encoding(name_encoding)

        if identifier is None and commitment is None:
            raise UserFacingException("Must specify identifier or commitment")
        if identifier is not None and commitment is not None:
            raise UserFacingException("Must not specify both identifier and commitment")

        if identifier is not None and not allow_existing and self.network is not None:
            name_exists = True
            try:
                await self.name_show(identifier, name_encoding=name_encoding.value, value_encoding='hex')
            except NameNotFoundError:
                name_exists = False
            except NameSemiExpiredError:
                pass
            if name_exists:
                raise NameAlreadyExistsError("The name is already registered")

        fee_policy = self._get_fee_policy(fee, feerate)
        domain_addr = from_addr.split(',') if from_addr else None
        domain_coins = from_coins.split(',') if from_coins else None
        change_addr = await self._resolver(change_addr, wallet)
        if domain_addr is not None:
            domain_addr = list(await asyncio.gather(*(self._resolver(a, wallet) for a in domain_addr)))

        if identifier is not None:
            identifier_bytes = name_from_str(identifier, name_encoding)
            validate_identifier_length(identifier_bytes)
            memo = "Pre-Registration: " + format_name_identifier(identifier_bytes)
        else:
            commitment_bytes = bfh(commitment)
            validate_commitment_length(commitment_bytes)
            memo = "Pre-Registration: " + commitment

        if destination is None:
            destination = await _allocate_destination(self, memo, wallet)
        else:
            destination = await self._resolver(destination, wallet)

        if identifier is not None:
            name_op, salt = build_name_new(identifier_bytes, address=destination, password=password, wallet=wallet)
            salt_hex = salt.hex()
            commitment = name_op["commitment"].hex()
        else:
            name_op, salt = {"op": OP_NAME_NEW, "commitment": commitment_bytes}, None
            salt_hex = None

        final_outputs = []
        for o_address, o_amount in outputs:
            o_address = await self._resolver(o_address, wallet)
            final_outputs.append(PartialTxOutput.from_address_and_value(o_address, satoshis_or_max(o_amount)))
        amount_sat = satoshis_or_max(amount)
        name_output = PartialTxOutput.from_address_and_value(destination, amount_sat)
        name_output.add_name_op(name_op)
        final_outputs.append(name_output)

        tx = nmc_create_name_transaction(
            wallet,
            final_outputs,
            fee_policy=fee_policy,
            change_addr=change_addr,
            domain_addr=domain_addr,
            domain_coins=domain_coins,
            unsigned=unsigned,
            rbf=rbf,
            password=password,
            locktime=locktime,
        )
        return {"tx": tx.serialize(), "txid": tx.txid(), "salt": salt_hex, "commitment": commitment}

    @command('wp')
    async def name_firstupdate(
        self,
        identifier,
        salt=None,
        name_new_txid=None,
        value="",
        name_encoding='ascii',
        value_encoding='ascii',
        destination=None,
        amount=0.0,
        outputs=None,
        fee=None,
        feerate=None,
        from_addr=None,
        from_coins=None,
        change_addr=None,
        nocheck=False,
        unsigned=False,
        rbf=True,
        password=None,
        locktime=None,
        allow_early=False,
        wallet: Abstract_Wallet = None,
    ):
        """Create a name registration (NAME_FIRSTUPDATE) transaction.

        arg:str:identifier:The requested name identifier
        arg:str:salt:Hex salt for the pre-registration commitment (optional if deterministic)
        arg:txid:name_new_txid:Transaction ID of the pre-registration tx (optional if deterministic)
        arg:str:value:Initial value to assign to the name
        arg:str:name_encoding:Encoding for name identifier ('ascii', 'utf8', or 'hex')
        arg:str:value_encoding:Encoding for name value ('ascii', 'utf8', or 'hex')
        arg:str:destination:Namecoin address, contact or alias
        arg:decimal:amount:Extra NMC amount to attach above the 0.01 NMC name lock
        arg:json:outputs:Additional currency outputs as list of [address, amount]
        arg:decimal:fee:Transaction fee (absolute, in NMC)
        arg:decimal:feerate:Transaction fee rate (in swartz/vbyte)
        arg:str:from_addr:Comma-separated source wallet addresses
        arg:str:from_coins:Comma-separated source outpoints
        arg:str:change_addr:Change address
        arg:bool:nocheck:Do not verify aliases
        arg:bool:unsigned:Do not sign transaction
        arg:bool:rbf:Signal opt-in RBF
        arg:int:locktime:Set locktime block number
        arg:bool:allow_early:Allow creating registration before 12 confirmations on name_new
        """
        if outputs is None:
            outputs = []
        self.nocheck = nocheck
        name_encoding = Encoding(name_encoding)
        value_encoding = Encoding(value_encoding)

        fee_policy = self._get_fee_policy(fee, feerate)
        domain_addr = from_addr.split(',') if from_addr else None
        domain_coins = from_coins.split(',') if from_coins else None
        change_addr = await self._resolver(change_addr, wallet)
        if domain_addr is not None:
            domain_addr = list(await asyncio.gather(*(self._resolver(a, wallet) for a in domain_addr)))

        identifier_bytes = name_from_str(identifier, name_encoding)
        validate_identifier_length(identifier_bytes)
        value_bytes = name_from_str(value, value_encoding)
        validate_value_length(value_bytes)

        if salt is None:
            txid_filter = [name_new_txid] if name_new_txid is not None else None
            name_inputs = wallet.get_spendable_coins(
                None,
                confirmed_only=False if allow_early else None,
                include_names=True,
                only_uno_txids=txid_filter,
            )
            for new_input in name_inputs:
                new_op = new_input.name_op
                if new_op is None or new_op["op"] != OP_NAME_NEW:
                    continue
                salt_bytes = wallet.name_salt(identifier_bytes, new_input.address, password)
                commitment = build_name_commitment(identifier_bytes, salt_bytes)
                if commitment == new_op["commitment"]:
                    name_new_txid = new_input.prevout.txid.hex()
                    break
            else:
                raise NamePreRegistrationNotFound("name_new input with matching commitment not found")
        else:
            salt_bytes = bfh(salt)
        validate_salt_length(salt_bytes)

        if name_new_txid is None:
            raise NamePreRegistrationNotFound("Must specify name_new_txid when providing an explicit salt")

        if not allow_early:
            conf = wallet.adb.get_tx_height(name_new_txid).conf
            if conf < 12:
                remaining_conf = 12 - conf
                raise NamePreRegistrationPendingError(
                    f"The name pre-registration is still pending; wait {remaining_conf} more blocks"
                )

        name_op = {
            "op": OP_NAME_FIRSTUPDATE,
            "name": identifier_bytes,
            "salt": salt_bytes,
            "value": value_bytes,
        }
        memo = "Registration: " + format_name_identifier(identifier_bytes)

        if destination is None:
            destination = await _allocate_destination(self, memo, wallet)
        else:
            destination = await self._resolver(destination, wallet)

        final_outputs = []
        for o_address, o_amount in outputs:
            o_address = await self._resolver(o_address, wallet)
            final_outputs.append(PartialTxOutput.from_address_and_value(o_address, satoshis_or_max(o_amount)))
        amount_sat = satoshis_or_max(amount)
        name_output = PartialTxOutput.from_address_and_value(destination, amount_sat)
        name_output.add_name_op(name_op)
        final_outputs.append(name_output)

        tx = nmc_create_name_transaction(
            wallet,
            final_outputs,
            fee_policy=fee_policy,
            change_addr=change_addr,
            domain_addr=domain_addr,
            domain_coins=domain_coins,
            unsigned=unsigned,
            rbf=rbf,
            password=password,
            locktime=locktime,
            name_input_txids=[name_new_txid],
            allow_unconfirmed_name_input=allow_early,
        )
        return tx.serialize()

    @command('wpn')
    async def name_update(
        self,
        identifier,
        value=None,
        name_encoding='ascii',
        value_encoding='ascii',
        destination=None,
        amount=0.0,
        outputs=None,
        fee=None,
        feerate=None,
        from_addr=None,
        from_coins=None,
        change_addr=None,
        nocheck=False,
        unsigned=False,
        rbf=True,
        password=None,
        locktime=None,
        wallet: Abstract_Wallet = None,
    ):
        """Create a name update or renewal transaction.

        arg:str:identifier:The requested name identifier
        arg:str:value:New value for the name (omit to renew with current value)
        arg:str:name_encoding:Encoding for name identifier ('ascii', 'utf8', or 'hex')
        arg:str:value_encoding:Encoding for name value ('ascii', 'utf8', or 'hex')
        arg:str:destination:Namecoin address, contact or alias (optional; transfer if external)
        arg:decimal:amount:Extra NMC amount to attach above the 0.01 NMC name lock
        arg:json:outputs:Additional currency outputs as list of [address, amount]
        arg:decimal:fee:Transaction fee (absolute, in NMC)
        arg:decimal:feerate:Transaction fee rate (in swartz/vbyte)
        arg:str:from_addr:Comma-separated source wallet addresses
        arg:str:from_coins:Comma-separated source outpoints
        arg:str:change_addr:Change address
        arg:bool:nocheck:Do not verify aliases
        arg:bool:unsigned:Do not sign transaction
        arg:bool:rbf:Signal opt-in RBF
        arg:int:locktime:Set locktime block number
        """
        if outputs is None:
            outputs = []
        self.nocheck = nocheck
        name_encoding = Encoding(name_encoding)
        value_encoding = Encoding(value_encoding)

        fee_policy = self._get_fee_policy(fee, feerate)
        domain_addr = from_addr.split(',') if from_addr else None
        domain_coins = from_coins.split(',') if from_coins else None
        change_addr = await self._resolver(change_addr, wallet)
        if domain_addr is not None:
            domain_addr = list(await asyncio.gather(*(self._resolver(a, wallet) for a in domain_addr)))

        renew = False
        if value is None:
            list_results = await self.name_list(
                identifier,
                name_encoding=name_encoding.value,
                value_encoding=value_encoding.value,
                wallet=wallet,
            )
            if not list_results:
                raise NameNotFoundError(f"Name {identifier!r} not found in wallet")
            item = list_results[0]
            expires_in = item["expires_in"]
            if expires_in is None or expires_in > constants.net.NAME_EXPIRATION - 12:
                raise NameUpdatedTooRecentlyError(
                    "Name was updated too recently to safely determine current value. "
                    "Either wait or specify an explicit value."
                )
            value = item["value"]
            renew = True

        identifier_bytes = name_from_str(identifier, name_encoding)
        validate_identifier_length(identifier_bytes)
        value_bytes = name_from_str(value, value_encoding)
        validate_value_length(value_bytes)
        name_op = {"op": OP_NAME_UPDATE, "name": identifier_bytes, "value": value_bytes}
        memo = ("Renew: " if renew else "Update: ") + format_name_identifier(identifier_bytes)

        if destination is None:
            destination = await _allocate_destination(self, memo, wallet)
        else:
            destination = await self._resolver(destination, wallet)

        final_outputs = []
        for o_address, o_amount in outputs:
            o_address = await self._resolver(o_address, wallet)
            final_outputs.append(PartialTxOutput.from_address_and_value(o_address, satoshis_or_max(o_amount)))
        amount_sat = satoshis_or_max(amount)
        name_output = PartialTxOutput.from_address_and_value(destination, amount_sat)
        name_output.add_name_op(name_op)
        final_outputs.append(name_output)

        tx = nmc_create_name_transaction(
            wallet,
            final_outputs,
            fee_policy=fee_policy,
            change_addr=change_addr,
            domain_addr=domain_addr,
            domain_coins=domain_coins,
            unsigned=unsigned,
            rbf=rbf,
            password=password,
            locktime=locktime,
            name_input_identifiers=[identifier_bytes],
        )
        return tx.serialize()

    @command('wpn')
    async def name_autoregister(
        self,
        identifier,
        value="",
        name_encoding='ascii',
        value_encoding='ascii',
        destination=None,
        amount=0.0,
        fee=None,
        feerate=None,
        from_addr=None,
        from_coins=None,
        change_addr=None,
        nocheck=False,
        rbf=True,
        password=None,
        locktime=None,
        allow_existing=False,
        wallet: Abstract_Wallet = None,
    ):
        """Pre-register a name, broadcast NAME_NEW, and queue NAME_FIRSTUPDATE for 12 confirmations.

        arg:str:identifier:The requested name identifier
        arg:str:value:Initial value to assign to the name
        arg:str:name_encoding:Encoding for name identifier ('ascii', 'utf8', or 'hex')
        arg:str:value_encoding:Encoding for name value ('ascii', 'utf8', or 'hex')
        arg:str:destination:Namecoin address, contact or alias
        arg:decimal:amount:Extra NMC amount to attach above the 0.01 NMC name lock
        arg:decimal:fee:Transaction fee (absolute, in NMC)
        arg:decimal:feerate:Transaction fee rate (in swartz/vbyte)
        arg:str:from_addr:Comma-separated source wallet addresses
        arg:str:from_coins:Comma-separated source outpoints
        arg:str:change_addr:Change address
        arg:bool:nocheck:Do not verify aliases
        arg:bool:rbf:Signal opt-in RBF
        arg:int:locktime:Set locktime block number
        arg:bool:allow_existing:Allow pre-registering a name that is already registered
        """
        value_bytes = name_from_str(value, Encoding(value_encoding))
        validate_value_length(value_bytes)

        amount_dec = to_decimal(amount)
        new_result = await self.name_new(
            identifier,
            name_encoding=name_encoding,
            amount=amount_dec + Decimal('0.005'),
            fee=fee,
            feerate=feerate,
            from_addr=from_addr,
            from_coins=from_coins,
            change_addr=change_addr,
            nocheck=nocheck,
            rbf=rbf,
            password=password,
            locktime=locktime,
            allow_existing=allow_existing,
            wallet=wallet,
        )
        new_txid = new_result["txid"]
        new_salt = new_result["salt"]
        new_tx = new_result["tx"]

        status = await self.addtransaction(new_tx, wallet=wallet)
        if not status:
            raise Exception("Error adding name pre-registration to wallet")

        new_addr = None
        for o in Transaction(new_tx).outputs():
            if o.name_op is not None:
                new_addr = o.address
                break

        firstupdate_txid = None
        try:
            firstupdate_tx = await self.name_firstupdate(
                identifier,
                new_salt,
                new_txid,
                value=value,
                name_encoding=name_encoding,
                value_encoding=value_encoding,
                destination=destination,
                amount=amount_dec,
                fee=fee,
                feerate=feerate,
                from_addr=new_addr,
                change_addr=change_addr,
                nocheck=nocheck,
                rbf=rbf,
                password=password,
                locktime=locktime,
                allow_early=True,
                wallet=wallet,
            )
            firstupdate_txid = await self.queuetransaction(
                firstupdate_tx, 12, trigger_txid=new_txid, wallet=wallet
            )
            await self.broadcast(new_tx)
        except Exception:
            if firstupdate_txid:
                wallet.adb.unqueue_transaction(firstupdate_txid)
            try:
                await self.removelocaltx(new_txid, wallet=wallet)
            except Exception:
                pass
            wallet.save_db()
            raise

        return {
            "name_new_txid": new_txid,
            "name_firstupdate_txid": firstupdate_txid,
            "salt": new_salt,
        }

    @command('w')
    async def queuetransaction(
        self,
        tx,
        trigger_depth,
        trigger_txid=None,
        trigger_name=None,
        name_encoding='ascii',
        wallet: Abstract_Wallet = None,
    ):
        """Queue a transaction for automatic broadcast once trigger confirmations are reached.

        arg:tx:tx:Serialized transaction (hexadecimal)
        arg:int:trigger_depth:Confirmations required before broadcasting
        arg:txid:trigger_txid:Trigger when this txid reaches trigger_depth confirmations
        arg:str:trigger_name:Trigger when this name reaches trigger_depth confirmations
        arg:str:name_encoding:Encoding for trigger_name ('ascii', 'utf8', or 'hex')
        """
        if (trigger_txid is None) == (trigger_name is None):
            raise UserFacingException("You must specify exactly one of trigger_txid or trigger_name.")

        txid = Transaction(tx).txid()
        send_when = {
            "txid": trigger_txid,
            "name": trigger_name,
            "name_encoding": name_encoding,
            "confirmations": int(trigger_depth),
        }
        queue_item = {
            "tx": tx,
            "sendWhen": send_when,
        }
        if not wallet.adb.queue_transaction(txid, queue_item):
            return False
        wallet.save_db()
        return txid

    @command('wn')
    async def updatequeuedtransactions(self, wallet: Abstract_Wallet = None):
        """Broadcast any queued transactions whose confirmation trigger has been reached."""
        lock = getattr(wallet, '_nmc_queued_lock', None)
        if lock is None:
            lock = asyncio.Lock()
            wallet._nmc_queued_lock = lock

        async with lock:
            errors = {}
            to_unqueue = []

            for txid, queue_item in list(wallet.db.queued_transactions.items()):
                # Already confirmed in our locally verified wallet DB -> unqueue cleanly
                if wallet.adb.get_tx_height(txid).conf >= 1:
                    to_unqueue.append(txid)
                    continue

                send_when = queue_item["sendWhen"]
                trigger_txid = send_when.get("txid")
                trigger_name = send_when.get("name")
                trigger_name_encoding = send_when.get("name_encoding", "ascii")
                trigger_depth = send_when["confirmations"]

                chain_height = self.network.get_local_height()
                current_depth = 0

                if trigger_name is not None:
                    try:
                        show = await self.name_show(
                            trigger_name, name_encoding=trigger_name_encoding, value_encoding='hex'
                        )
                        current_depth = chain_height - show["height"] + 1
                    except NameNotFoundError:
                        current_depth = constants.net.NAME_EXPIRATION
                    except Exception:
                        continue

                if trigger_txid is not None:
                    current_depth = wallet.adb.get_tx_height(trigger_txid).conf

                if current_depth >= trigger_depth:
                    tx_hex = queue_item["tx"]
                    try:
                        await self.broadcast(tx_hex)
                        to_unqueue.append(txid)
                    except Exception as e:
                        kind = _classify_queued_broadcast_error(wallet, txid, tx_hex, e)
                        if kind == 'already_accepted':
                            to_unqueue.append(txid)
                        elif kind == 'permanent':
                            errors[txid] = str(e)
                            to_unqueue.append(txid)
                        else:
                            # Keep queued on transient network/lag/reorg/immature errors so
                            # NAME_FIRSTUPDATE (and any non-deterministic salt) is never lost.
                            errors[txid] = str(e)

            for txid in to_unqueue:
                wallet.adb.unqueue_transaction(txid)
            wallet.save_db()

            return (errors == {}), errors

    @command('n')
    async def name_show(
        self,
        identifier,
        name_encoding='ascii',
        value_encoding='ascii',
        options=None,
        wallet: Abstract_Wallet = None,
    ):
        """Look up the current SPV-verified data for the given name.

        arg:str:identifier:The requested name identifier
        arg:str:name_encoding:Encoding for name identifier ('ascii', 'utf8', or 'hex')
        arg:str:value_encoding:Encoding for name value ('ascii', 'utf8', or 'hex')
        arg:json:options:Optional Namecoin-Core-style options dict (nameEncoding, valueEncoding)
        """
        from ..interface import RequestCorrupted, assert_hash256_str, assert_hex_str

        if options is not None:
            if "nameEncoding" in options:
                name_encoding = options["nameEncoding"]
            if "valueEncoding" in options:
                value_encoding = options["valueEncoding"]

        name_encoding = Encoding(name_encoding)
        value_encoding = Encoding(value_encoding)

        identifier_bytes = name_from_str(identifier, name_encoding)
        sh = name_identifier_to_scripthash(identifier_bytes)

        # Prefer protocol >= 1.4.3 single-round-trip proof; fall back to scripthash history.
        proof_items = await self.network.get_name_value_proof(sh)
        used_value_proof = proof_items is not None
        if used_value_proof:
            # Never trust server ordering: sort confirmed candidates newest-first by (height, tx_merkle.pos)
            candidates = [
                c for c in proof_items
                if isinstance(c, dict) and _is_strict_int(c.get("height"))
            ]
            candidates.sort(
                key=lambda c: (
                    0 if c["height"] <= 0 else 1,
                    -c["height"],
                    -_safe_merkle_pos(c.get("tx_merkle")),
                )
            )
        else:
            txs = await self.network.get_history_for_scripthash(sh)
            candidates = [
                c for c in reversed(txs)
                if isinstance(c, dict) and _is_strict_int(c.get("height"))
            ]
            candidates.sort(key=lambda c: (0 if c["height"] <= 0 else 1, -c["height"]))

        chain = self.network.blockchain()
        local_chain_height = self.network.get_local_height()
        server_chain_height = self.network.get_server_height()
        if local_chain_height <= 0 or server_chain_height > local_chain_height + 12:
            raise NotSynchronizedException(
                f'The blockchain is still syncing (local chain height {local_chain_height}, '
                f'server chain height {server_chain_height})'
            )
        if not constants.net.TESTNET and hasattr(chain, 'is_tip_stale') and chain.is_tip_stale():
            raise NotSynchronizedException(
                f'Local blockchain tip at height {local_chain_height} is stale; '
                'cannot safely verify name expiration'
            )

        # Base expiration/verification windows strictly on our PoW-verified local chain height
        # so an unverified server_chain_height cannot falsely expire a live name.
        unexpired_height = local_chain_height - constants.net.NAME_EXPIRATION + 1
        un_semi_expired_height = local_chain_height - constants.net.NAME_SEMI_EXPIRATION + 1
        unverified_height = local_chain_height - 12 + 1
        effective_server_tip = min(max(server_chain_height, local_chain_height), local_chain_height + 12)
        unmined_height = effective_server_tip - 18 + 1

        tx_best = None
        expired_tx_exists = False
        expired_tx_height = None
        semi_expired_tx_exists = False
        semi_expired_tx_height = None
        unmined_tx_exists = False
        unmined_tx_height = None

        for tx_candidate in candidates:
            h = tx_candidate["height"]
            if h <= 0:
                unmined_tx_exists = True
                unmined_tx_height = h
                continue
            if h < unexpired_height:
                expired_tx_exists = True
                if expired_tx_height is None:
                    expired_tx_height = h
                continue
            if h < un_semi_expired_height:
                semi_expired_tx_exists = True
                if semi_expired_tx_height is None:
                    semi_expired_tx_height = h
                continue
            if h > unverified_height:
                if h > unmined_height:
                    unmined_tx_exists = True
                    unmined_tx_height = h
                    continue
                raise NotSynchronizedException(
                    f'The blockchain is still syncing (latest purported transaction height {h}, '
                    f'local chain height {local_chain_height}, server chain height {server_chain_height})'
                )
            tx_best = tx_candidate
            break

        if unmined_tx_exists and tx_best is None:
            raise NameUnconfirmedError(
                f'Name is purportedly unconfirmed (registration height {unmined_tx_height}, '
                f'latest verified height {unverified_height})'
            )
        if tx_best is None and semi_expired_tx_exists:
            raise NameSemiExpiredError(
                f"Name is purportedly semi-expired (latest renewal height {semi_expired_tx_height}, "
                f"latest un-semi-expired height {un_semi_expired_height}); if this name is yours, "
                "renew it ASAP to restore resolution and avoid losing ownership of the name"
            )
        if tx_best is None and expired_tx_exists:
            raise NameExpiredError(
                f"Name is purportedly expired (latest renewal height {expired_tx_height}, "
                f"latest unexpired height {unexpired_height})"
            )
        if tx_best is None:
            raise NameNeverExistedError("Name purportedly never existed")

        height = tx_best["height"]
        if used_value_proof:
            raw_tx_hex = tx_best.get("tx")
            if not isinstance(raw_tx_hex, str) or not raw_tx_hex:
                raise RequestCorrupted("missing tx hex in get_value_proof candidate")
            assert_hex_str(raw_tx_hex)
            tx = Transaction(raw_tx_hex)
            txid = tx.txid()
            pos, merkle_branch = _extract_merkle_proof_fields(tx_best.get("tx_merkle"))
            header = await _ensure_header_for_height(self.network, height)
            if header is None:
                raise NotSynchronizedException(f"Missing verified block header at height {height}")
            verify_tx_is_in_block(txid, merkle_branch, pos, header, height)
        else:
            # Verify all candidates at the winning height and pick the highest verified block pos
            same_height_cands = [c for c in candidates if c["height"] == height]
            header = await _ensure_header_for_height(self.network, height)
            if header is None:
                raise NotSynchronizedException(f"Missing verified block header at height {height}")
            best_verified = None  # (pos, txid)
            for cand in same_height_cands:
                cand_txid = cand.get("tx_hash")
                assert_hash256_str(cand_txid)
                merkle = await self.network.get_merkle_for_transaction(cand_txid, height)
                if not isinstance(merkle, dict) or height != merkle.get('block_height'):
                    raise RequestCorrupted(
                        f'requested height {height} differs from received height '
                        f'{merkle.get("block_height") if isinstance(merkle, dict) else merkle!r} for txid {cand_txid}'
                    )
                pos, merkle_branch = _extract_merkle_proof_fields(merkle)
                verify_tx_is_in_block(cand_txid, merkle_branch, pos, header, height)
                if best_verified is None or pos > best_verified[0]:
                    best_verified = (pos, cand_txid)
            txid = best_verified[1]

            if wallet and wallet.db.get_transaction(txid) is not None:
                tx = wallet.db.get_transaction(txid)
            else:
                raw = await self.network.get_transaction(txid)
                if not raw:
                    raise Exception(f"Unknown transaction (txid {txid})")
                tx = Transaction(raw)
            if tx.txid() != txid:
                raise Exception(f"txid mismatch ({tx.txid()} vs {txid})")

        for idx, o in enumerate(tx.outputs()):
            if o.name_op is not None and "name" in o.name_op:
                if o.name_op["name"] != identifier_bytes:
                    continue
                chain = self.network.blockchain()
                expires_in, expires_time = name_expiration_datetime_estimate(height, chain)
                semi_expires_in, semi_expires_time = name_expiration_datetime_estimate(
                    height, chain, blocks_func=name_semi_expires_in
                )
                is_mine = wallet.is_mine(o.address) if wallet else None
                return {
                    "name": name_to_str(o.name_op["name"], name_encoding),
                    "name_encoding": name_encoding.value,
                    "value": name_to_str(o.name_op["value"], value_encoding),
                    "value_encoding": value_encoding.value,
                    "txid": txid,
                    "vout": idx,
                    "address": o.address,
                    "height": height,
                    "expires_in": expires_in,
                    "expires_time": _round_ts(expires_time),
                    "expired": False,
                    "semi_expires_in": semi_expires_in,
                    "semi_expires_time": _round_ts(semi_expires_time),
                    "semi_expired": False,
                    "ismine": is_mine,
                }

        raise Exception(f"missing name op (txid {txid})")

    @command('n')
    async def name_history(
        self,
        identifier,
        name_encoding='ascii',
        value_encoding='ascii',
        wallet: Abstract_Wallet = None,
    ):
        """Look up the SPV-verified history of updates for the given name (oldest first).

        arg:str:identifier:The requested name identifier
        arg:str:name_encoding:Encoding for name identifier ('ascii', 'utf8', or 'hex')
        arg:str:value_encoding:Encoding for name value ('ascii', 'utf8', or 'hex')
        """
        from ..interface import RequestCorrupted, assert_hash256_str

        name_encoding = Encoding(name_encoding)
        value_encoding = Encoding(value_encoding)

        identifier_bytes = name_from_str(identifier, name_encoding)
        sh = name_identifier_to_scripthash(identifier_bytes)

        txs = await self.network.get_history_for_scripthash(sh)
        if not txs:
            raise NameNeverExistedError("Name purportedly never existed")

        chain = self.network.blockchain()
        verified_entries = []

        for tx_item in txs:
            if not isinstance(tx_item, dict):
                raise RequestCorrupted(f"invalid history item: {tx_item!r}")
            txid = tx_item.get("tx_hash")
            height = tx_item.get("height")
            if not _is_strict_int(height):
                raise RequestCorrupted(f"invalid history height: {height!r}")
            if height <= 0:
                continue
            assert_hash256_str(txid)

            header = await _ensure_header_for_height(self.network, height)
            if header is None:
                raise NotSynchronizedException(f"Missing verified block header at height {height}")
            merkle = await self.network.get_merkle_for_transaction(txid, height)
            if not isinstance(merkle, dict) or height != merkle.get('block_height'):
                raise RequestCorrupted(
                    f'requested height {height} differs from received height '
                    f'{merkle.get("block_height") if isinstance(merkle, dict) else merkle!r} for txid {txid}'
                )
            pos, merkle_branch = _extract_merkle_proof_fields(merkle)
            verify_tx_is_in_block(txid, merkle_branch, pos, header, height)

            tx = wallet.db.get_transaction(txid) if wallet else None
            if tx is None:
                raw = await self.network.get_transaction(txid)
                if not raw:
                    raise Exception(f"Unknown transaction (txid {txid})")
                tx = Transaction(raw)
            if tx.txid() != txid:
                raise Exception(f"txid mismatch ({tx.txid()} vs {txid})")

            for idx, o in enumerate(tx.outputs()):
                if o.name_op is None or "name" not in o.name_op:
                    continue
                if o.name_op["name"] != identifier_bytes:
                    continue

                expires_in, expires_time = name_expiration_datetime_estimate(height, chain)
                expired = expires_in <= 0 if expires_in is not None else None
                semi_expires_in, semi_expires_time = name_expiration_datetime_estimate(
                    height, chain, blocks_func=name_semi_expires_in
                )
                semi_expired = semi_expires_in <= 0 if semi_expires_in is not None else None

                op_code = o.name_op.get("op")
                op_type = {
                    OP_NAME_FIRSTUPDATE: "name_firstupdate",
                    OP_NAME_UPDATE: "name_update",
                    OP_NAME_NEW: "name_new",
                }.get(op_code)

                entry = {
                    "name": name_to_str(o.name_op["name"], name_encoding),
                    "name_encoding": name_encoding.value,
                    "value": name_to_str(o.name_op["value"], value_encoding),
                    "value_encoding": value_encoding.value,
                    "txid": txid,
                    "vout": idx,
                    "address": o.address,
                    "height": height,
                    "expires_in": expires_in,
                    "expires_time": _round_ts(expires_time),
                    "expired": expired,
                    "semi_expires_in": semi_expires_in,
                    "semi_expires_time": _round_ts(semi_expires_time),
                    "semi_expired": semi_expired,
                    "ismine": wallet.is_mine(o.address) if wallet else None,
                }
                if op_type is not None:
                    entry["op"] = op_type
                verified_entries.append((height, pos, entry))
                break

        if not verified_entries:
            raise NameNeverExistedError("Name purportedly never existed")

        verified_entries.sort(key=lambda item: (item[0], item[1]))
        return [entry for _h, _pos, entry in verified_entries]
