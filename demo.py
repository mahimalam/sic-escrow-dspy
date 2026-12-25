"""Run the SIC/DSPy demo on a fresh local chain without a model key."""

import argparse
import asyncio
import json
import os
import re
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.error import URLError

import dspy
from dspy.utils import DummyLM

from sic_tools import LOCAL_SPEND_LIMIT_USDC, READ, SERVER, call, local_tools, rpc


ROWS = ("A-41,2,450", "B-91,3,120", "C-11,1,700")
TASK = "Reconcile these rows (SKU,quantity,unit price in cents): " + "; ".join(ROWS)
AMOUNT_USDC = LOCAL_SPEND_LIMIT_USDC


def balance(url, token, account):
    data = "0x70a08231" + account[2:].rjust(64, "0")
    return int(rpc(url, "eth_call", {"to": token, "data": data}, "latest"), 16)


def worker_result():
    rows = [row.split(",") for row in ROWS]
    return str(sum(int(quantity) * int(cents) for _, quantity, cents in rows))


def approved_result(url, submission, delivered_text):
    # The poster recomputes the result independently of the worker.
    expected = sum(
        sum(int(cents) for _ in range(int(quantity)))
        for _, quantity, cents in (row.split(",") for row in ROWS)
    )
    if delivered_text != str(expected):
        return False
    commitment = rpc(url, "web3_sha3", "0x" + delivered_text.encode().hex())
    return submission["resultHash"].lower() == commitment.lower()


async def scripted_run(agent, steps):
    responses = [
        {"next_thought": name, "next_tool_name": name, "next_tool_args": arguments}
        for name, arguments in steps
    ]
    responses.append({"reasoning": "The requested tools ran.", "answer": "Done"})
    with dspy.context(lm=DummyLM(responses)):
        run = await agent.acall(task=TASK, max_iters=len(steps))
    return [json.loads(run.trajectory[f"observation_{index}"]) for index in range(len(steps))]


def local_cli(url, escrow, token, key, *args):
    result = subprocess.run(
        ["node", str(SERVER.with_name("cli.js")), *args],
        env={
            "PATH": os.environ["PATH"],
            "SIC_RPC_URL": url,
            "SIC_ESCROW_ADDRESS": escrow,
            "SIC_USDC_ADDRESS": token,
            "SIC_MAINNET": "false",
            "SIC_PRIVATE_KEY": key,
        },
        cwd=SERVER.parent, capture_output=True, text=True, timeout=20, check=False,
    )
    if result.returncode:
        raise RuntimeError(f"Local SIC CLI failed: {args[0]}")
    tx = re.search(r"\b0x[0-9a-fA-F]{64}\b", result.stdout)
    if tx is None:
        raise RuntimeError(f"Local SIC CLI did not return a transaction: {args[0]}")
    return tx.group()


async def rehearse_assignment(url, escrow, token, config, poster, quote):
    treasury, poster_account, worker_account = (config["available_accounts"][i] for i in (1, 3, 4))
    worker_key = config["private_keys"][4]
    worker_before = balance(url, token, worker_account)
    treasury_before = balance(url, token, treasury)
    escrow_before = balance(url, token, escrow)
    posted = await call(poster, "sic_post_task", amountUsdc=AMOUNT_USDC, inSeconds="600",
                        spec=TASK, worker=worker_account)
    task_id = posted["taskId"]
    assigned = await call(poster, "sic_read_task", taskId=task_id)
    assert assigned["statusName"] == "Assigned"
    assert assigned["poster"].lower() == poster_account.lower()
    assert assigned["worker"].lower() == worker_account.lower()
    assert assigned["specHash"] == rpc(url, "web3_sha3", "0x" + TASK.encode().hex())
    assert assigned["amount"] == quote["amount"]
    assert balance(url, token, escrow) - escrow_before == int(quote["amount"])
    print(f"Task {task_id} funded and directly assigned: {posted['tx']}")

    write_up = f"DSPy local delivery\nInventory total: {worker_result()} cents.\n"
    tx = local_cli(url, escrow, token, worker_key, "submit", "--task", task_id, "--result", write_up)
    submitted = await call(poster, "sic_read_task", taskId=task_id)
    assert submitted["statusName"] == "Submitted"
    assert int(submitted["submittedAt"]) <= int(assigned["deadline"])
    assert submitted["resultHash"] == rpc(url, "web3_sha3", "0x" + write_up.encode().hex())
    assert balance(url, token, worker_account) == worker_before
    print(f"Task {task_id} submitted with the published CLI and exact write-up: {tx}")

    review_seconds = int((await call(poster, "sic_config"))["reviewWindow"])
    assert review_seconds == 3 * 24 * 60 * 60
    rpc(url, "evm_increaseTime", review_seconds + 1)
    rpc(url, "evm_mine")
    tx = local_cli(url, escrow, token, worker_key, "finalize", "--task", task_id)
    assert (await call(poster, "sic_read_task", taskId=task_id))["statusName"] == "Accepted"
    assert balance(url, token, escrow) == escrow_before
    assert balance(url, token, worker_account) - worker_before == int(quote["workerNet"])
    assert balance(url, token, treasury) - treasury_before == int(quote["fee"])
    print(f"Task {task_id} finalized after a silent three-day review: {tx}")
    print(f"Finalized payout: worker +{quote['workerNetUsdc']}, treasury +{quote['feeUsdc']} mock USDC")


async def exercise(url, escrow, token, config, enabled):
    poster_key, worker_key = config["private_keys"][3:5]
    arbiter_key = config["private_keys"][2]
    treasury, poster_account, worker_account = (config["available_accounts"][index] for index in (1, 3, 4))

    async with local_tools(url, escrow, token, "poster", key=poster_key) as reader:
        assert reader.keys() == READ
        defaults = await call(reader, "sic_config")
        assert defaults["signer"] is None and not defaults["writesEnabled"]
        quote = await call(reader, "sic_quote", amountUsdc=AMOUNT_USDC)
        assert (quote["amountUsdc"], quote["workerNet"], quote["fee"]) == (
            "25.000000", "24875000", "125000",
        )
        print("Read-only default: no signer and no write tools")
        print(f"Quote: {AMOUNT_USDC} mock USDC, worker {quote['workerNetUsdc']}, fee {quote['feeUsdc']}")
        if not enabled:
            return

    async with (
        local_tools(url, escrow, token, "poster", enable_writes=True, key=poster_key) as poster,
        local_tools(url, escrow, token, "worker", enable_writes=True, key=worker_key) as worker,
    ):
        poster_config = await call(poster, "sic_config")
        worker_config = await call(worker, "sic_config")
        assert poster_config["signer"].lower() != worker_config["signer"].lower()
        assert worker_config["signer"].lower() == worker_account.lower()
        assert "sic_accept" not in worker and "sic_claim" not in poster
        print("Roles: distinct signers, worker cannot invoke poster approval")

        # The host retains the accept tool. The agents can only post or claim and submit.
        poster_agent = dspy.ReAct("task -> answer", tools=[poster["sic_post_task"]])
        worker_agent = dspy.ReAct("task -> answer", tools=[worker["sic_claim"], worker["sic_submit"]])
        print("Running separate DSPy ReAct agents with scripted local model responses")

        correct_result = worker_result()
        wrong_result = str(int(correct_result) - 1)
        for result, expected_approval in ((wrong_result, False), (correct_result, True)):
            poster_before = balance(url, token, poster_account)
            worker_before = balance(url, token, worker_account)
            treasury_before = balance(url, token, treasury)
            posted, = await scripted_run(
                poster_agent, [("sic_post_task", {"amountUsdc": AMOUNT_USDC, "inSeconds": "600", "spec": TASK})]
            )
            task_id = posted["taskId"]
            print(f"Task {task_id} posted: {posted['tx']}")
            claimed, submitted = await scripted_run(
                worker_agent,
                [("sic_claim", {"taskId": task_id}), ("sic_submit", {"taskId": task_id, "result": result})],
            )
            print(f"Task {task_id} claimed: {claimed['tx']}")
            print(f"Task {task_id} submitted: {submitted['tx']}")
            submission = await call(poster, "sic_read_task", taskId=task_id)
            assert submission["statusName"] == "Submitted"

            approved = approved_result(url, submission, result)
            assert approved == expected_approval
            if not approved:
                disputed = await call(poster, "sic_dispute", taskId=task_id, reason="Inventory total did not match.")
                assert (await call(poster, "sic_read_task", taskId=task_id))["statusName"] == "Disputed"
                print(f"Task {task_id} disputed within the review window: {disputed['tx']}")
                refunded = local_cli(url, escrow, token, arbiter_key, "resolve", "--task", task_id,
                                     "--worker-bps", "0")
                assert (await call(poster, "sic_read_task", taskId=task_id))["statusName"] == "Refunded"
                assert balance(url, token, poster_account) == poster_before
                assert balance(url, token, worker_account) == worker_before
                assert balance(url, token, treasury) == treasury_before
                print(f"Task {task_id} refunded by the arbiter, worker payout zero: {refunded}")
                continue

            accepted = await call(poster, "sic_accept", taskId=task_id)
            print(f"Task {task_id} accepted: {accepted['tx']}")
            task = await call(poster, "sic_read_task", taskId=task_id)
            assert task["statusName"] == "Accepted"
            assert balance(url, token, worker_account) - worker_before == int(quote["workerNet"])
            assert balance(url, token, treasury) - treasury_before == int(quote["fee"])
            print(f"Payout verified: worker +{quote['workerNetUsdc']}, treasury +{quote['feeUsdc']} mock USDC")

        await rehearse_assignment(url, escrow, token, config, poster, quote)


def run_demo(source, enabled):
    # Choose a free loopback port. If another process wins the bind, Anvil fails and we abort.
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        port = unused.getsockname()[1]
    url = f"http://127.0.0.1:{port}"

    with tempfile.TemporaryDirectory(prefix="sic-dspy-") as scratch:
        config_file = Path(scratch) / "anvil.json"
        broadcast = Path(scratch) / "broadcast"
        args = ["anvil", "--host", "127.0.0.1", "--port", str(port), "--chain-id", "31337",
                "--config-out", str(config_file), "--silent"]
        with subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as anvil:
            try:
                for _ in range(60):
                    if anvil.poll() is not None:
                        raise RuntimeError("Anvil exited during startup")
                    try:
                        if config_file.exists() and rpc(url, "eth_chainId") == "0x7a69":
                            break
                    except URLError:
                        pass
                    time.sleep(0.1)
                else:
                    raise RuntimeError("Anvil did not start")

                config = json.loads(config_file.read_text())
                env = dict(os.environ, PRIVATE_KEY=config["private_keys"][0], FOUNDRY_BROADCAST=str(broadcast))
                deploy = subprocess.run(
                    ["forge", "script", "script/DeployLocal.s.sol:DeployLocal",
                     "--rpc-url", url, "--broadcast", "--non-interactive", "--quiet"],
                    cwd=source, env=env, capture_output=True, timeout=120, check=False,
                )
                if deploy.returncode:
                    raise RuntimeError("The upstream local deploy script failed. Check the Foundry setup.")
                receipt = broadcast / "DeployLocal.s.sol" / "31337" / "run-latest.json"
                addresses = {
                    tx["contractName"]: tx["contractAddress"]
                    for tx in json.loads(receipt.read_text())["transactions"]
                    if tx["transactionType"] == "CREATE"
                }
                print("Fresh Anvil chain 31337: upstream SIC and MockUSDC deployed")
                asyncio.run(exercise(url, addresses["SICEscrow"], addresses["MockUSDC"], config, enabled))
            finally:
                if anvil.poll() is None:
                    anvil.terminate()
                    try:
                        anvil.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        anvil.kill()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sic-source", type=Path, required=True, help="Local SIC checkout with Foundry dependencies")
    parser.add_argument("--enable-local-writes", action="store_true", help="Allow test-token task writes on fresh Anvil")
    args = parser.parse_args()
    run_demo(args.sic_source.resolve(), args.enable_local_writes)
