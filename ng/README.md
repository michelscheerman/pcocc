# pcocc-ng

Python 3 rewrite of pcocc (Private Cloud On a Compute Cluster). This
sub-project coexists with the legacy Python 2.7 tree at the repository
root until feature parity is reached; see the migration plan milestones.

- Target: Python 3.9+ (EL9 system Python), asyncio-first, typed.
- Distribution name `pcocc-ng`, console script `pcocc-ng`; the import
  package stays `pcocc` (always installed in its own venv).

## Development

```bash
cd ng
uv sync                      # creates a 3.9 venv (pinned in .python-version)
uv run pytest                # tests
uv run ruff check src tests  # lint
uv run mypy src              # types
uv run pcocc-ng --help       # the CLI
```

Configuration is read from `/etc/pcocc` (override with
`PCOCC_CONFIG_DIR`) and `~/.pcocc` (override with `PCOCC_USER_CONF_DIR`).

## Status

Implemented so far (milestones M0–M5 and the core of M7):

- `errors`, `context` (replaces the legacy `Config` singleton),
  `util.proc` (CommandRunner seam with `FakeRunner` for tests)
- `kvstore`: KeyStore interface + in-memory implementation with
  revisions, CAS, blocking waits and TTL semantics; etcd v3 client
  (`kvstore/etcd3.py`) built on grpc.aio from vendored protos
  (regenerate with `./gen_proto.sh`), per-user credential/role
  provisioning (`kvstore/auth.py`)
- `batch`: the four legacy key namespaces (`batch/keys.py`), the
  BatchManager base binding them to the KeyStore, the Slurm manager
  (env parsing, squeue/scontrol via the runner seam, rank map through
  the store) and the standalone LocalManager (atomic job allocation,
  heartbeats)
- `net`: cluster-wide IDAllocator (VXLAN keys/pkeys) on KV
  compare-and-swap, state-compatible with legacy pcocc; sqlite-backed
  resource Tracker with refcounted rollback; NetDev/VEth/TAP/netns via
  ip(8) and OVS bridges/flows/VXLAN tunnels via ovs-vsctl/ofctl, all
  through the runner seam; NAT in a dedicated `pcocc` nftables table;
  Ethernet address plans, OpenFlow programs (incl. the L3 NAT rewrite
  tables) and dnsmasq invocations as pure functions golden-pinned to
  the legacy transcripts; and the node orchestration
  (`net/worker.py`): init/cleanup of the shared external bridge and
  alloc/free/load of per-cluster resources — internal bridge, taps,
  VXLAN tunnels, flood groups, master netns + dnsmasq, reverse NAT —
  with state published through the key/value store and full rollback
  via the tracker
- `cluster`: the Cluster/VM model parsed from template definitions
  (`mytpl:3,...`), ranks mapped to hosts through the batch manager
- `hypervisor`: pure qemu argv builder (golden-tested against the
  legacy flag spelling/ordering), QMP client on `qemu.qmp`
  (stop/cont/migrate/drive-backup/dump/HMP), VM state machine
  published to the key/value store, checkpoint/restore and disk-save
  flows (lzop migration streams, drive-backup polling, fsfreeze hook),
  hwloc topology + NUMA vcpu binding behind a fakeable provider, and
  the qemu launch path (CoW snapshot disks, cloud-init seed ISO)
- `config`: Pydantic models and loaders for `networks.yaml`,
  `resources.yaml`, `templates.yaml` (inheritance, placeholders),
  `repos.yaml`, `batch.yaml`
- `images`: content-addressed object store (byte-compatible with legacy
  repositories), image manager (import/export/copy/resize/revisions/GC)
  with qemu-img behind the runner seam
- `agent`: the frozen `agent.proto` (wire-compatible with the legacy
  Go guest agent) generated alongside the etcd protos; per-user CA and
  per-host mTLS certificates on the `cryptography` package (legacy
  YAML serialization preserved, SANs added for modern TLS stacks); the
  TBON tree overlay (`agent/tbon.py`): grpc.aio TreeNode servers with
  subtree routing and a TreeClient, endpoints published through the
  store; and the typed command surface (`agent/client.py`: liveness,
  exec/kill/listexec, guest file ops, checkpoint/save/dump/monitor)
  and the virtio-serial transport (`agent/transport.py`):
  newline-delimited base64 AgentMessage framing with tag-correlated
  request/reply. The multicast streaming RPC (route_stream) and the
  full command surface (exec/attach/IO) are the remaining M7 work
- `cli`: `pcocc-ng template list/show`, `pcocc-ng image
  list/show/repo list` (read-only subset)

Not yet validated against a real etcd server, Slurm cluster or
qemu/KVM host — the etcd3 client is exercised by an in-process fake
etcd gRPC servicer, the Slurm manager by canned squeue/scontrol
transcripts, and the hypervisor by an in-process fake QMP server plus
golden argv tests. Real-cluster validation (auth/munge, watch
compaction, salloc/sbatch interactivity, actually booting a KVM guest
and checkpointing it) is flagged for a staging environment.
