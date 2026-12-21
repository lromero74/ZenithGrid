# Desktop Build Options — Member 1: The Windows Leg on Our Own Hardware

**Task:** investigation/design only (nothing changed, installed, or built).
Work out how ZenithGrid's Windows desktop build can run fast on our own
hardware instead of GitHub Actions, per Louis's Dec 19, 2026 directive:
every tagged web release gets a matching desktop release at the same
cadence; Actions takes 3–4 hours; no paid runners.

**Evidence base:** `.github/workflows/build-installers.yml`,
`deployment/build-binary.sh`, `deployment/build-installer-binary.sh`
(read in full), plus read-only VirtualBox/host probes of fedora on
Dec 19, 2026 ~00:13–00:20 PST (VBoxManage showvminfo / guestproperty /
showmediuminfo; nothing was started, stopped, or executed in the guest).

---

## 1. What the Windows leg actually needs from its machine

Stripped of GitHub-isms, the windows-2022 leg is a sequence any real
Windows x86-64 machine can run:

1. **Full-history git checkout** at the `installer-v*` tag. Not optional
   decoration: `build-binary.sh` bakes the app version with
   `git describe --tags --match 'v[0-9]*...'` under `set -e`, so the
   guest needs git *and* the tags, or the build dies before compiling.
2. **Python 3.12** (`python3.12` on PATH). The scripts create a dedicated
   venv (`deployment/.nuitka-build-venv`), pip-install the full backend
   requirements plus Nuitka into it.
3. **Node 20 + npm** — the app build runs `npm ci && npm run build` for
   the frontend before compiling.
4. **MSVC development environment** (the workflow's `ilammy/msvc-dev-cmd`
   step): Visual Studio 2022 Build Tools with the C++ workload. Nuitka
   does **not** compile the generated C with MSVC (MSVC dies with C1002
   heap exhaustion on the giant generated files) — it uses **clang-cl**
   (`--clang --jobs=1 --low-memory`). But clang-cl still consumes the
   **MSVC STL headers** and the Windows SDK/MSVC link toolchain, so the
   VS2022 install is load-bearing, not vestigial.
5. **clang-cl that pairs with the VS2022 STL.** This is the exact fault
   line from PR #72's history: the workflow pins `windows-2022` because
   the `windows-latest` image pairs a VS2026 STL (needs Clang 22+) with
   Clang 20 and nothing compiles (STL1000). The workflow's preflight
   step compiles and *runs* a 3-line STL program with clang-cl before
   the hour-long builds — any local machine must pass the same
   preflight, and the LLVM version chosen must be one that accepts the
   VS2022 STL (the windows-2022 image's Clang generation, i.e. LLVM
   ≤ 21 against VS2022's STL; pin and preflight, don't guess).
6. **Git Bash** (Git for Windows). Both build scripts are bash; the
   workflow runs them with `shell: bash`, and the scripts branch on
   `MINGW*|MSYS*` for the Windows venv layout.
7. **Redis on localhost:6379 for the verify step.** The frozen app
   refuses to boot without Redis; `build-binary.sh`'s Windows arm does
   `choco install redis -y` if `redis-server` is missing, so the guest
   also needs **Chocolatey** (or a pre-installed Redis/Memurai).
8. **Admin rights**: `Add-MpPreference -ExclusionPath` for the workspace
   (fresh Nuitka onefile executables get killed by Defender real-time
   protection seconds after launch, masquerading as a crashed verify
   step), plus choco installs.
9. **Outbound internet**: pip, npm, git, and Nuitka's
   `--assume-yes-for-downloads` all fetch.
10. **PowerShell** for packaging: the app zip is made with
    `Compress-Archive`, guarded by the PR #85 fix — kill any surviving
    `zenithgrid`/`zenithgrid-installer` processes first (a still-running
    verified binary locks the .exe and Compress-Archive's failure is
    non-terminating by default), `$ErrorActionPreference='Stop'`, one
    retry after a settle delay. Any local driver must reproduce this
    step verbatim; it exists because the Dec 17 proof run went green
    with the app zip silently missing.
11. **The verify step runs the built binaries** (`verify-binary.py`
    launches the app, polls `:8100/api/health`, fetches the SPA; the
    installer binary is launched and must serve its wizard page). The
    build machine must be able to *execute* what it built — this single
    fact kills every cross-compile-only scheme (see §4b).

Outputs: `zenithgrid-installer-windows-x64.exe` and
`zenithgrid-app-windows-x64.zip` (real size ~190 MB; the workflow
refuses anything under 50 MB). The release job (SHA256SUMS + `gh
release create/upload`) is OS-agnostic and already has a proven local
path — the Dec 18 installer-v5.0.18 release was published manually via
the API after the workflow's own publish job failed.

**Where the 3–4 hours go** (honest framing): the app binary's Nuitka
compile is deliberately serialized (`--jobs=1 --low-memory`) because
parallel compilation of the giant translation units OOM-killed runners.
Serialization means the C-compile phase is essentially single-core —
a local machine does not need many cores to match a runner, it needs
one decent core, warm caches, and no queue. GitHub legs also start
stone cold every run: fresh venv, full pip install, `npm ci`, no
Nuitka/pip/npm cache. A persistent local machine keeps all of that
warm between releases.

---

## 2. The asset: fedora's "Windows" VirtualBox VM — what the probes show

Verified Dec 19, 2026 (read-only):

| Fact | Value |
|---|---|
| Host | fedora (production host), Intel i7-8809G (4C/8T), 31 GB RAM (21 GB used, ~9 GB available with prod running), VirtualBox 7.2.22 (RPM Fusion) |
| VM | "Windows", uuid omitted (local identifier), **state: running** since 2026-12-18 15:32 UTC |
| Guest OS | Windows 11 (64-bit), build 10.0.26200.8246, EFI firmware |
| Guest resources | 3 vCPU, 8 GB RAM, VDI 80 GB capacity / 43.5 GB on disk (host root volume, 293 GB free) |
| Guest Additions | **7.2.6 installed and at run level 3** (full userland services up; VBoxSF shared-folder driver present in guest) |
| Session | 1 user logged in ("LocalUser") |
| Network | NAT only (guest 10.0.2.15), no port forwards, no host-only/bridged adapter; outbound internet via NAT works by construction |
| Not configured | **No shared folders**, clipboard/drag-and-drop disabled, VRDE off, autostart off, no snapshots |
| Provenance hint | The VM folder contains ddrescue logs dated Nov 14, 2026 — the VDI appears to be a rescued clone of a physical Windows disk, not a purpose-built build machine |
| Host repo | `~/ZenithGrid` checkout on fedora is at v5.0.18 — a ready source-staging point |

**Can the host drive it?** The mechanism exists: Guest Additions at run
level 3 means `VBoxManage guestcontrol` (run / copyto / copyfrom) is
available *if* we have guest credentials, and GA is current enough
(7.2.6 guest vs 7.2.22 host is a normal minor skew). But today there is
**no working automation channel into the guest**: no guestcontrol
credentials on file, no SSH server known to be installed, no shared
folder, no NAT port forward. Everything about driving it unattended
must be set up once, interactively.

**What state is the guest toolchain in?** Unknown — and unknowable
without logging in, which this investigation deliberately did not do.
There is no evidence obtainable from outside that VS2022 Build Tools,
LLVM/clang-cl, Python 3.12, Node 20, Git for Windows, or Chocolatey
exist in this guest, and the ddrescue provenance suggests a general-
purpose Windows install rather than a provisioned builder. The safe
assumption is: **bare Windows 11; everything in §1 must be installed.**

**Driving it unattended, once provisioned** — the workable pattern:
- **Control channel:** guestcontrol with a dedicated build account
  (credentials into the vault), or — cleaner and closer to how the team
  already drives fedora — install Windows OpenSSH Server in the guest
  plus a NAT port forward (e.g. host 127.0.0.1:2222 → guest 22), giving
  the host plain ssh/scp into the guest. Either works; SSH ages better.
- **Elevation:** builds need admin at exactly two moments (Defender
  exclusion, choco). Pre-set the Defender exclusion once during
  provisioning and pre-install Redis, and the build itself runs
  unprivileged. If anything still needs elevation at build time, run
  the build via a Scheduled Task with "highest privileges" triggered
  on demand (`schtasks /run`) rather than fighting UAC through
  guestcontrol.
- **Source in:** `git clone`/pull inside the guest over NAT (public
  repo, tags included), or stage a tarball from the host's
  `~/ZenithGrid` checkout. Guest-side clone is simpler and satisfies
  the full-history requirement natively.
- **Artifacts out:** shared folder (add one read/write mapping on a
  host staging dir; VBoxSF driver is already in the guest) or scp.
  Prefer this over guestcontrol copyfrom for the ~190 MB zip.
- **Lifecycle:** autostart is off; a host-side driver script does
  `VBoxManage startvm --type headless` if the VM isn't running (it
  currently is), waits for GA heartbeat, runs the build, pulls
  artifacts, and leaves the VM running (Louis uses it interactively).
  Take a **"build-ready" snapshot** after provisioning and offer a
  revert-to-snapshot step per release — cheap insurance against a
  polluted builder, and the current snapshot list is empty.

**Speed expectations, honestly:** the serialized Nuitka compile is
single-core-bound; an i7-8809G core is in the same class as the Azure
vCPUs behind windows-2022, so the raw compile is unlikely to be
dramatically faster than the runner's. The wins are everything around
it: no Actions queue, no cold venv/pip/npm/Nuitka downloads (the
persistent VM keeps `.nuitka-build-venv`, pip and npm caches warm),
and the three OS legs run **concurrently on our own hardware** instead
of as three hosted legs. A realistic target for the Windows leg is
roughly 1–2 hours warm versus its share of the 3–4-hour Actions run,
improving once caches and any safe parallelism are proven. Anyone
promising 20 minutes for this leg is selling something.

**Production-contention caveat (must not be buried):** fedora is the
*production* host — a 4-physical-core NUC that also runs the ZenithGrid
trader. A 3-vCPU guest compiling flat-out for 1–2 hours will contend
with production for those cores. Mitigations exist (`VBoxManage
controlvm --cpuexecutioncap`, keeping the VM at 3 vCPU, scheduling
desktop builds in a window Louis accepts), and the trader is not
compile-class CPU-hungry — but this is the one option with a real
blast radius on prod, and it should be Louis's explicit call, with the
execution cap set conservatively for the first proof build.

---

## 3. Recommended path: provision the fedora Windows VM as the Windows builder

It is the only option that is (a) real Windows x86-64 on hardware we
own, (b) already installed, running, and GA-equipped, and (c) driven
from the same host that already stages production releases. The gaps
are all one-time setup, not research:

**Gaps to close (one interactive provisioning session + host scripting):**
1. Guest credentials for automation (build account; into the vault) —
   Louis provides/approves once.
2. Toolchain install in the guest: VS2022 Build Tools (C++ workload),
   LLVM (version preflighted against the VS2022 STL), Python 3.12,
   Node 20 LTS, Git for Windows, Chocolatey, Redis. Then run the
   workflow's own clang-cl STL preflight in the guest — it must pass
   before anything else matters.
3. One-time admin setup: Defender exclusion for the build workspace,
   OpenSSH Server (if the SSH control channel is chosen) + NAT port
   forward, shared folder for artifacts.
4. Snapshot the provisioned VM as "build-ready".
5. Host-side driver script (source in → workflow steps in → artifacts
   out → size/SHA256 verification on the host), mirroring the
   workflow's Windows steps *verbatim*, including the PR #85 packaging
   guard.
6. Decide the production-contention policy (execution cap / build
   window) with Louis before the first real release build.

**The first proof build** (mirrors the workflow's own `dry_run` idea):
- Provision per above; snapshot.
- In the guest, clone the repo at the current `installer-v*` tag
  (installer-v5.0.18, whose GitHub-built artifacts already exist as a
  ground-truth comparison set).
- Run the Windows steps end-to-end unattended from the host driver:
  bake `_version.py`, installer binary build, app binary build
  (its in-script verify steps run the binaries and poll health —
  passing them in the guest *is* the functional proof), PowerShell
  packaging with the Stop-Process guard.
- Pull both artifacts to the host; check the zip ≥ 50 MB floor
  (expect ~190 MB), generate SHA256SUMS, and compare the artifact
  *set* against the published installer-v5.0.18 assets (names, layout,
  rough sizes — binaries won't be byte-identical and don't need to be).
- Record wall-clock per step. Success = both artifacts produced
  unattended, in-guest verifies green, and a total time that beats the
  Actions leg. Then the same driver runs per release tag, and the
  release/publish step reuses the proven local API path.

---

## 4. Alternatives, assessed honestly

### (a) Windows build on Louis's Mac — not recommended for Windows

The Mac is the right home for the **macOS** leg (native toolchain,
already how the Rust builds ship). For Windows it fails on facts, not
effort: if the Mac is Apple Silicon, its Windows VMs run Windows-on-ARM
— this build needs x86-64 Windows with the MSVC STL/clang-cl pairing
and an x64 verified binary; running that toolchain under ARM emulation
is unproven, and this build's entire failure history (STL/Clang
pairing, C1002, the locked verified .exe) lives in exactly the corners
emulation stresses. If the Mac is Intel, a Windows VM there merely
duplicates the fedora VM with extra steps and puts a release-critical
build on Louis's daily-driver laptop. Either way it would also require
VM software Louis has never mentioned owning. Verdict: Mac = macOS leg;
do not route Windows through it.

### (b) Cross-compiling Windows from Linux — no

Three independent blockers, any one sufficient:
- **Nuitka doesn't cross-compile.** It compiles generated C with the
  host platform's toolchain for the host platform. `--clang` on Linux
  produces ELF binaries with glibc, not Windows PE binaries.
- **The clang-cl route is MSVC-ABI-specific.** clang-cl works because
  it consumes the real MSVC STL headers and Windows SDK on a Windows
  machine inside a vcvars environment. Linux-side approximations
  (llvm-mingw) target the MinGW ABI — a different C++ ABI and runtime
  than the MSVC STL this build is pinned to — and xwin-style clang-cl
  cross setups, while real for hand-rolled CMake projects, do not
  cover Nuitka's Windows mode, which assumes Windows paths, vcvars,
  and Windows-host downloads throughout.
- **The build must run what it builds.** `verify-binary.py` launches
  the Windows .exe and polls its HTTP health; packaging is PowerShell
  `Compress-Archive` with a Windows process-kill guard; the Defender
  step is Windows-only. None of that exists on Linux, and Wine is an
  unproven research project for this app, not a pipeline.
PR #72/#85's lessons point the same way: every Windows failure so far
was a native-toolchain corner case. Cross-compiling moves the build
*away* from the environment where those corners are understood.

### (c) Keep the Windows leg on GitHub Actions — fallback only

Works today (post-PR #88 the publish job is fixed, though unproven
end-to-end until the next installer tag), costs no money on a public
repo, but keeps the 3–4-hour wall Louis has rejected as the standing
arrangement. Reasonable as the fallback while the VM path is proven,
not as the plan.

---

## 5. Bottom line

- **Recommended:** provision fedora's already-running Windows 11 VM as
  the Windows builder (§3), driven from the host, with a snapshot-
  protected "build-ready" state and a driver that mirrors the workflow
  steps verbatim. Linux leg on the host/VM infrastructure and macOS
  leg on Louis's Mac follow the same local-first pattern; the publish
  step is already proven locally via the API.
- **Biggest gap:** the guest is an *unprovisioned, unautomated*
  Windows install today — no toolchain evidence, no credentials, no
  control channel (no guestcontrol creds, no SSH, no shared folder,
  no port forward). Everything depends on one interactive provisioning
  session inside the VM; until that happens, nothing about the Windows
  leg can run locally at all. Secondary, and Louis's explicit call:
  the build shares a 4-core production host with the live trader, so
  the first builds should run under a CPU execution cap.

*— Member 1 (Windows), desktop-build options committee. Investigation
only: no systems were changed, nothing was installed, no builds ran.*
