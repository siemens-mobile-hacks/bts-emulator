# BTS

GSM/GPRS network 001-01 for the emulator.

## Run

```sh
docker compose up -d      # start the network
docker compose down       # stop it
```

Emulators:

```sh
pmb887x-emu --fullflash EL71.bin --gsm-trxmux 127.0.0.1:5750                              # number 1000
pmb887x-emu --fullflash EL71.bin --gsm-trxmux 127.0.0.1:5750 --sim-imsi 001010000001001   # number 1001
```

Every next emulator needs its own `--sim-imsi`.
The number is the last 9 IMSI digits without leading zeros.
By default 4 emulators can run at once, `BTS_CELLS=24` in `.env` allows 24.

SMS center: `+1234`.

USSD: `*#100#` answers the phone number, `*#101#` the IMSI, `*#102#` keeps the dialogue open, `*#200#` is a two-step menu, and `*#201#` is followed by a request from the network.

## Internet and MMS

Operator settings from the 2000s work without changes, so the phone does not need to be reconfigured.

A phone without settings receives them by SMS after the first registration.
Manual settings:

| Setting | Value |
| --- | --- |
| APN | any, for example `internet` |
| User, password | any |
| Proxy | none |
| MMS center | `http://172.16.32.1:8002/` |
| MMS proxy | none |

## Configuration

Settings are in `.env.default`.
Put changed values in `.env` and run `docker compose up -d --force-recreate`.

### Emulators on other machines

By default only emulators on the same machine can connect.
To listen on all addresses, set in `.env`:

```sh
TRXMUX_ADDRESS=0.0.0.0
```

An address of one network interface also works.
Connections are not authenticated, so use this only in a trusted network.

Then start the emulator with the address of the machine that runs the network:

```sh
pmb887x-emu --fullflash EL71.bin --gsm-trxmux 192.168.1.10:5750
```

### Operators

Operator proxies and MMS centers are taken from `config/operators.csv`.
