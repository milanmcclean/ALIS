"""Front-end test: the gateway round-trips a Job to a local in-process orchestrator and gets a
result, config resolves the Spark endpoint (PC fallback), and health surfaces through the gateway.
Run under ALIS_CONFIG=local.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from config.loader import load_config
from gateway.gateway import Gateway, InProcessOrchestratorClient

results: dict[str, bool] = {}


def main() -> None:
    cfg = load_config()
    print(f"Environment: {cfg['_environment']}")

    # 1. gateway round trip: submit a Job -> get a status/result back (in-process orchestrator)
    gw = Gateway(cfg, client=InProcessOrchestratorClient())
    job_id = gw.submit_job("general_assist", instruction="hello from the gateway",
                           parameters={"mode": "knowledge_qa"})
    res = gw.result(job_id)
    status = gw.status(job_id)
    print(f"\nsubmitted {job_id} -> status={status['status']} result={res['result']}")
    results["gateway round trip returns a result"] = (
        res["status"] == "completed"
        and res["result"]["output"]["echo"] == "hello from the gateway")

    # 2. config resolves the Spark endpoint, with the PC fallback locally
    ep = gw.spark_endpoint()
    gwcfg = cfg.get("gateway") or {}
    results["config resolves Spark endpoint (PC fallback)"] = (
        ep.startswith("http") and "orchestrator_endpoint" in gwcfg
        and "spark_tailscale_host" in gwcfg)
    print(f"spark endpoint: {ep}  (host={gwcfg.get('spark_tailscale_host')})")

    # 3. health surfaces through the gateway
    h = gw.health()
    results["gateway surfaces health"] = h.get("status") == "ok"

    _summary()
    sys.exit(0 if all(results.values()) else 1)


def _summary() -> None:
    print("\n=== test_frontend summary ===")
    for k, v in results.items():
        print(f"  [{'PASS' if v else 'FAIL'}] {k}")


if __name__ == "__main__":
    main()
