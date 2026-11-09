===============================================================================
 ALIS PLATFORM — OFFLINE INSTALL USB  (staged offline-install system)
===============================================================================

WHAT THIS IS
  A download-nothing-on-target install kit. Two machines, two architectures:
    • FRONT-END PC   — x86_64 / WSL2 — runs the bespoke UI (:5174) + BFF (:8250)
    • DGX SPARK      — ARM64 (aarch64) — runs the models + RAG + image stack
  Everything installs OFFLINE from assets staged on this USB. The target pulls
  NOTHING from the network.

-------------------------------------------------------------------------------
USB LAYOUT (at the USB root)
-------------------------------------------------------------------------------
  alis-frontend/                 the front-end tree (incl. node_modules/ + dist/)
  alis-orchestrator/                    the compute tree
  assets-frontend/{wheels,images}/  x86_64 assets (staged NOW on the build PC)
  assets-spark/{ollama,models,wheels,images}/  ARM64 assets (staged ON THE COMPUTE NODE)
  stage-frontend-assets.sh          (x86) populate assets-frontend
  install-frontend.sh               (x86, OFFLINE) install the front-end
  INSTALL-frontend.bat              (Windows) double-click → runs install-frontend.sh in WSL
  stage-spark-assets.sh             (ARM, ON SPARK) populate assets-spark
  install-spark.sh                  (ARM, OFFLINE, ON SPARK) install the compute stack
  README.txt                        this file

-------------------------------------------------------------------------------
*** THE #1 FAILURE MODE: ARCHITECTURE MISMATCH (x86_64 vs ARM64) ***
-------------------------------------------------------------------------------
  Wheels, the Ollama binary, and docker images are ARCH-SPECIFIC. x86_64 assets
  will NOT run on the ARM64 Spark and vice-versa.
    • assets-frontend/ = x86_64 — staged on THIS PC by stage-frontend-assets.sh
    • assets-spark/     = ARM64  — staged ON THE SPARK by stage-spark-assets.sh
  Both Spark scripts HARD-REFUSE to run on a non-ARM machine (`uname -m` guard).
  NEVER populate assets-spark/ from the x86 PC.

-------------------------------------------------------------------------------
WHAT IS RUNNABLE NOW vs ON THE COMPUTE NODE
-------------------------------------------------------------------------------
  RUNNABLE NOW (x86 build PC):
    - stage-frontend-assets.sh   (download x86 wheels)         ✔ tested on x86
    - install-frontend.sh        (offline front-end install)   ✔ offline path tested on x86
  ON THE COMPUTE NODE (ARM64 Spark, hardware present):
    - stage-spark-assets.sh      (ARM pulls/saves)             ✖ NOT run on x86 (by design)
    - install-spark.sh           (offline Spark install)       ✖ runs on the Spark only

-------------------------------------------------------------------------------
MODELS
-------------------------------------------------------------------------------
  compute/models.yaml records the model plan; config/config.spark.yaml model_tiers is the
  runtime switch. This compute-node kit predates the current plan: update it before relying on it.

-------------------------------------------------------------------------------
INSTALL — FRONT-END (office x86 PC)
-------------------------------------------------------------------------------
  1. Plug in the USB.
  2. Double-click INSTALL-frontend.bat  (runs install-frontend.sh inside WSL, tees a log).
  3. Set ALIS_ORCH_URL to the orchestrator on :8200 (see INSTALLATION.md).
  4. Browse to http://127.0.0.1:5174/.
  The systemd units (alis-uiapi, alis-frontend) are installed + enabled,
  so the front door returns automatically on every reboot.

INSTALL — SPARK (ARM64, hardware day)
  1. On a Spark with network: run stage-spark-assets.sh (fills assets-spark/, ARM64).
  2. Move the USB to the sealed Spark: run install-spark.sh (offline), then finish per
     INSTALLATION.md section 1.

-------------------------------------------------------------------------------
SAFE-EJECT  &  BOOT-ORDER CAVEAT
-------------------------------------------------------------------------------
  • SAFE-EJECT: after install, `sync` then eject from the OS before unplugging —
    pulling a USB mid-write corrupts the NVMe staging partition.
  • BOOT ORDER: DETACH the USB before rebooting the office PC — an attached USB
    can hijack BIOS boot order and stop the machine booting from its internal disk.

-------------------------------------------------------------------------------
TRIGGER MODEL  —  double-click is the default
-------------------------------------------------------------------------------
  The supported trigger is the manual double-click (INSTALL-frontend.bat).
  A zero-click HID / BadUSB auto-run trigger (USB emulates a keyboard to launch the
  installer with no user action) is a DOCUMENTED FUTURE OPTION ONLY — it is NOT
  built and NOT shipped here. It would need explicit sign-off (it is indistinguishable
  from an attack technique) and is out of scope for this kit.
===============================================================================
