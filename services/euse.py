#!/usr/bin/env python3
"""External USSD entity (EUSE) of osmo-hlr for the emulator tests.

Connects to the GSUP server of osmo-hlr as EUSE-sx1 (osmo-hlr.cfg routes *#200# and *#201# to it) and answers:
- *#200# asks "Pick 1 or 2" with an unstructuredSS-Request and ends with "You picked <answer>";
- *#201# ends with "Network dialogue follows", then starts a network initiated dialogue with the unstructuredSS-Request
  "Reply please", which the mobile is expected to cancel. osmo-hlr cannot carry more of a network initiated dialogue:
  it rejects the empty Return Result that acknowledges an unstructuredSS-Notify (3GPP TS 24.090 5.2.1), and it
  crashes on an answer to the request, which it hands to an internal USSD handler.

3GPP TS 24.090 describes the dialogues, 3GPP TS 24.080 and 29.002 the components, 3GPP TS 23.038 6.1.2.3 the
USSD packing. GSUP and its IPA framing follow libosmocore (gsup.h, ipaccess.h).
"""

import socket
import struct
import threading
import time

HLR_GSUP = ("127.0.0.1", 4222)
EUSE_NAME = b"EUSE-sx1"
RECONNECT_DELAY_S = 1
NETWORK_DIALOGUE_DELAY_S = 2
NETWORK_SESSION_BASE = 0x45000000
NETWORK_SESSION_MASK = 0x00FFFFFF

IPA_HEADER_BYTES = 3
IPA_PROTO_CCM = 0xFE
IPA_PROTO_OSMO = 0xEE
IPA_EXT_GSUP = 0x05
IPA_PING = 0x00
IPA_PONG = 0x01
IPA_ID_GET = 0x04
IPA_ID_RESP = 0x05
IPA_ID_ACK = 0x06
IPA_TAG_SERNR = 0x00
IPA_TAG_UNITNAME = 0x01
IPA_TAG_UNIT = 0x08
IPA_UNIT_ID = b"0/0/0"

GSUP_PROC_SS_REQUEST = 0x20
GSUP_PROC_SS_RESULT = 0x22
GSUP_IMSI = 0x01
GSUP_SESSION_ID = 0x30
GSUP_SESSION_STATE = 0x31
GSUP_SS_INFO = 0x35
STATE_BEGIN = 1
STATE_CONTINUE = 2
STATE_END = 3

TAG_INTEGER = 0x02
TAG_OCTET_STRING = 0x04
TAG_SEQUENCE = 0x30
TAG_INVOKE = 0xA1
TAG_RETURN_RESULT = 0xA2
OP_PROCESS_USS_REQUEST = 59
OP_USS_REQUEST = 60
NETWORK_INVOKE_ID = 1
DCS_GSM7 = 0x0F
GSM7_CR = 0x0D

MENU_CODE = "*#200#"
NETWORK_CODE = "*#201#"


def tlv(tag, value):
    length = bytes([len(value)]) if len(value) < 0x80 else bytes([0x81, len(value)])
    return bytes([tag]) + length + value


def read_tlv(data, offset):
    tag = data[offset]
    length = data[offset + 1]
    offset += 2
    if length == 0x81:
        length = data[offset]
        offset += 1
    return tag, data[offset:offset + length], offset + length


def pack_ussd(text):
    """3GPP TS 23.038 6.1.2.3.1: septets packed like SMS; CR fills seven spare bits and doubles a final CR."""
    septets = list(text.encode("ascii"))
    ends_with_cr = len(septets) % 8 == 0 and septets and septets[-1] == GSM7_CR
    if len(septets) % 8 == 7 or ends_with_cr:
        septets.append(GSM7_CR)
    bits = 0
    count = 0
    packed = bytearray()
    for septet in septets:
        bits |= septet << count
        count += 7
        while count >= 8:
            packed.append(bits & 0xFF)
            bits >>= 8
            count -= 8
    if count:
        packed.append(bits & 0xFF)
    return bytes(packed)


def unpack_ussd(data):
    count = len(data) * 8 // 7
    value = int.from_bytes(data, "little")
    septets = [(value >> (7 * i)) & 0x7F for i in range(count)]
    if count % 8 == 0 and septets and septets[-1] == GSM7_CR:
        septets.pop()
    return bytes(septets).decode("ascii", errors="replace")


def ussd_arg(text):
    return tlv(TAG_SEQUENCE, tlv(TAG_OCTET_STRING, bytes([DCS_GSM7])) + tlv(TAG_OCTET_STRING, pack_ussd(text)))


def invoke(invoke_id, operation, text):
    return tlv(TAG_INVOKE, tlv(TAG_INTEGER, bytes([invoke_id])) + tlv(TAG_INTEGER, bytes([operation])) +
        ussd_arg(text))


def return_result(invoke_id, text):
    result = tlv(TAG_INTEGER, bytes([OP_PROCESS_USS_REQUEST])) + ussd_arg(text)
    return tlv(TAG_RETURN_RESULT, tlv(TAG_INTEGER, bytes([invoke_id])) + tlv(TAG_SEQUENCE, result))


def parse_component(component):
    """The type, invoke ID and USSD text of a component; the text is None when it has none."""
    kind, content, _ = read_tlv(component, 0)
    _, invoke_id, offset = read_tlv(content, 0)
    if kind == TAG_INVOKE:
        _, _, offset = read_tlv(content, offset)
        argument = content[offset:]
    elif kind == TAG_RETURN_RESULT and offset < len(content):
        _, result, _ = read_tlv(content, offset)
        _, _, result_offset = read_tlv(result, 0)
        argument = result[result_offset:]
    else:
        return kind, invoke_id[0], None
    _, sequence, _ = read_tlv(argument, 0)
    _, _, string_offset = read_tlv(sequence, 0)
    _, string, _ = read_tlv(sequence, string_offset)
    return kind, invoke_id[0], unpack_ussd(string)


def encode_imsi(imsi):
    digits = [int(digit) for digit in imsi] + ([0xF] if len(imsi) % 2 else [])
    return bytes(digits[i] | (digits[i + 1] << 4) for i in range(0, len(digits), 2))


def decode_imsi(data):
    digits = []
    for byte in data:
        digits += [byte & 0x0F, byte >> 4]
    return "".join(str(digit) for digit in digits if digit != 0xF)


class Euse:
    def __init__(self, sock):
        self.sock = sock
        self.lock = threading.Lock()
        self.menu_invokes = {}
        # osmo-hlr asserts on a session ID it still knows, so a restarted EUSE does not start from the same one.
        self.next_session = NETWORK_SESSION_BASE | (int(time.time()) & NETWORK_SESSION_MASK)

    def send_ipa(self, proto, payload):
        with self.lock:
            self.sock.sendall(struct.pack(">HB", len(payload), proto) + payload)

    def send_gsup(self, message_type, imsi, session_id, state, component):
        message = bytes([message_type]) + tlv(GSUP_IMSI, encode_imsi(imsi))
        message += tlv(GSUP_SESSION_ID, struct.pack(">I", session_id)) + tlv(GSUP_SESSION_STATE, bytes([state]))
        if component:
            message += tlv(GSUP_SS_INFO, component)
        self.send_ipa(IPA_PROTO_OSMO, bytes([IPA_EXT_GSUP]) + message)

    def handle_ccm(self, payload):
        if payload[0] == IPA_PING:
            self.send_ipa(IPA_PROTO_CCM, bytes([IPA_PONG]))
        elif payload[0] == IPA_ID_GET:
            response = bytes([IPA_ID_RESP])
            for tag, value in ((IPA_TAG_UNIT, IPA_UNIT_ID), (IPA_TAG_SERNR, EUSE_NAME), (IPA_TAG_UNITNAME, EUSE_NAME)):
                response += struct.pack(">HB", len(value) + 2, tag) + value + b"\x00"
            self.send_ipa(IPA_PROTO_CCM, response)
        elif payload[0] == IPA_ID_ACK:
            self.send_ipa(IPA_PROTO_CCM, bytes([IPA_ID_ACK]))

    def handle_gsup(self, message):
        ies = {}
        offset = 1
        while offset + 2 <= len(message):
            tag, value, offset = read_tlv(message, offset)
            ies[tag] = value
        imsi = decode_imsi(ies[GSUP_IMSI])
        session_id = struct.unpack(">I", ies[GSUP_SESSION_ID])[0]
        if ies[GSUP_SESSION_STATE][0] == STATE_END or GSUP_SS_INFO not in ies:
            self.menu_invokes.pop(session_id, None)
            return
        kind, invoke_id, text = parse_component(ies[GSUP_SS_INFO])
        print(f"{imsi}/{session_id:08x}: component {kind:02x}, invoke {invoke_id}, {text!r}", flush=True)
        if kind == TAG_INVOKE and text == MENU_CODE:
            self.menu_invokes[session_id] = invoke_id
            self.send_gsup(GSUP_PROC_SS_REQUEST, imsi, session_id, STATE_CONTINUE,
                invoke(invoke_id + 1, OP_USS_REQUEST, "Pick 1 or 2"))
        elif kind == TAG_RETURN_RESULT and session_id in self.menu_invokes:
            self.send_gsup(GSUP_PROC_SS_RESULT, imsi, session_id, STATE_END,
                return_result(self.menu_invokes.pop(session_id), f"You picked {text}"))
        elif kind == TAG_INVOKE and text == NETWORK_CODE:
            self.send_gsup(GSUP_PROC_SS_RESULT, imsi, session_id, STATE_END,
                return_result(invoke_id, "Network dialogue follows"))
            threading.Timer(NETWORK_DIALOGUE_DELAY_S, self.start_network_dialogue, [imsi]).start()

    def start_network_dialogue(self, imsi):
        session_id = self.next_session
        self.next_session += 1
        self.send_gsup(GSUP_PROC_SS_REQUEST, imsi, session_id, STATE_BEGIN,
            invoke(NETWORK_INVOKE_ID, OP_USS_REQUEST, "Reply please"))

    def run(self):
        buffer = b""
        while True:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise OSError("osmo-hlr closed the GSUP connection")
            buffer += chunk
            while len(buffer) >= IPA_HEADER_BYTES:
                length, proto = struct.unpack(">HB", buffer[:IPA_HEADER_BYTES])
                end = IPA_HEADER_BYTES + length
                if len(buffer) < end:
                    break
                payload = buffer[IPA_HEADER_BYTES:end]
                buffer = buffer[end:]
                if proto == IPA_PROTO_CCM:
                    self.handle_ccm(payload)
                elif proto == IPA_PROTO_OSMO and payload[0] == IPA_EXT_GSUP:
                    try:
                        self.handle_gsup(payload[1:])
                    except (IndexError, KeyError) as error:
                        print(f"malformed GSUP message skipped: {error!r}", flush=True)


def main():
    while True:
        try:
            with socket.create_connection(HLR_GSUP) as sock:
                print("connected to osmo-hlr", flush=True)
                Euse(sock).run()
        except OSError as error:
            print(f"EUSE: {error}", flush=True)
        time.sleep(RECONNECT_DELAY_S)


if __name__ == "__main__":
    main()
