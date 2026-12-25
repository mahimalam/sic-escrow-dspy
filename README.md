# SIC escrow tools for DSPy

Run two DSPy ReAct agents against SIC on a disposable local Anvil chain. The
poster posts an inventory reconciliation task. The worker claims it and
submits a result. The host recomputes the result and checks the on-chain
commitment before authorizing payment.

The adapter discovers tools from the published
[`sic-escrow-mcp` npm package](https://www.npmjs.com/package/sic-escrow-mcp).
The standalone server command is
[`npx -y sic-escrow-mcp`](https://github.com/siccfo/sic-escrow#mcp-quickstart).
DSPy makes the MCP calls through its native tool interface. The demo gives each
role a different test signer and scripts the agents' model responses, so it
needs no API key. The host keeps payment approval outside the agents.

## Run locally

Use Python 3.11, Node.js 20+ and Foundry (`forge` and `anvil` on PATH).
The recorded run uses Python 3.11, Node.js 24 and Foundry 1.7.1.
To verify from a clean temporary workspace, run:

```bash
bash verify.sh
```

The [GitHub Actions workflow](.github/workflows/verify.yml) runs the same
check. It verifies the default read-only configuration and the three
settlement paths without wallet credentials or paid API calls.

For repeated local runs, set up once from this repository:

```bash
git clone https://github.com/siccfo/sic-escrow.git ../sic-escrow
git -C ../sic-escrow checkout --detach 834b12def092c0008672f57defca35391e0a1e04
git clone --depth 1 --branch v1.11.0 https://github.com/foundry-rs/forge-std.git ../sic-escrow/lib/forge-std
git clone --depth 1 --branch v5.3.0 https://github.com/OpenZeppelin/openzeppelin-contracts.git ../sic-escrow/lib/openzeppelin-contracts
npm ci --ignore-scripts
python3.11 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

Run the two-agent demo with one command:

```bash
.venv/bin/python demo.py --sic-source ../sic-escrow --enable-local-writes
```

The upstream `DeployLocal.s.sol` deploys SIC and mock USDC. The demo reports
transaction hashes and checks token balances in three cases.

- A one-cent error is disputed during review. The test arbiter refunds the
  poster in full. The worker and treasury receive zero.
- A correct result is accepted after the verifier checks the amount and the
  submitted commitment. The worker receives 24.875 mock USDC and the treasury
  receives 0.125.
- A directly assigned task rehearses the bounty procedure. The worker submits
  the exact write-up through the published SDK's `sic submit` CLI. After the
  demo advances Anvil past the three-day review, `sic finalize` pays the same
  amounts.

[Verified local run](demo-output.txt)

Omit `--enable-local-writes` to load only read tools, without a signer. The
adapter requires loopback Anvil (chain 31337) and keeps Base mainnet disabled.
Anvil test credentials stay in a temporary directory and are never printed.

To attach SIC to a DSPy agent, open a `local_tools` context and pass the
specific `dspy.Tool` objects that agent needs to `dspy.ReAct`. Keep the
context open during the run. In `demo.py`, the host retains acceptance and
dispute tools, and each agent gets only the tools it needs.

[SIC source](https://github.com/siccfo/sic-escrow) ·
[Live task board](https://siccfo.github.io/sic-escrow/) ·
[Bounty P1](https://github.com/siccfo/sic-escrow/issues/111)
