# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

pcocc ("peacock", Private Cloud On a Compute Cluster) lets users of an HPC cluster spawn clusters of VMs on compute nodes as regular Slurm jobs. It orchestrates Qemu/KVM, Open vSwitch networking, and etcd-based state sharing across nodes.

**This is a Python 2.7 codebase** (see `tox.ini` envlist, `from Queue import Queue` imports, etc.). Do not introduce Python 3-only syntax or stdlib names.

## Commands

```bash
# Full test + lint run (what CI does)
tox

# Tests directly (requires pytest, pytest-mock, pytest-cov, mock, and pcocc importable, e.g. pip install -e .)
pytest
pytest tests/test_templates.py                       # one file
pytest tests/test_templates.py::test_name            # one test

# Lint
pylint --rcfile=pylintrc pcocc

# Docs (Sphinx; man pages are required by setup.py install data_files)
make -C docs html
make -C docs man

# Regenerate gRPC bindings after editing lib/pcocc/agent.proto
cd lib/pcocc && ./gen_proto.sh

# Build the Go guest agent
make -C agent
```

## Layout

The Python package lives in `lib/pcocc` (note `package_dir={'': 'lib'}` in `setup.py`). The single console entry point is `pcocc.scripts.cmd:cli`.

- `lib/pcocc/` — core package (one class/concern per CamelCase module)
- `lib/pcocc/scripts/cmd.py` — the entire Click-based CLI (~2100 lines): `ssh`, `scp`, `nc`, `display`, `console`, `batch`, `alloc`, `exec`, `save`, `ckpt`, `dump`, `reset`, `monitor-cmd`, `ps`, plus `template`/`image` groups and hidden `internal`/`agent` groups
- `lib/pcocc/scripts/click/`, `lib/pcocc/scripts/Shine/` — **vendored third-party code**; excluded from coverage (`.coveragerc`) and not to be modified
- `agent/` — Go guest agent running inside VMs, built separately, speaks the protocol defined in `lib/pcocc/agent.proto`
- `plugins/slurm/vm-setup.lua` — Slurm SPANK plugin (Lua) that sets up/tears down VM resources on compute nodes
- `confs/*.yaml` — system-wide config shipped to `/etc/pcocc`: `batch.yaml` (Slurm/etcd), `networks.yaml`, `resources.yaml`, `templates.yaml`, `repos.yaml`
- `docs/` — Sphinx sources, including man pages under `docs/source/manpages`
- `dist/` — RPM packaging scripts (`python setup.py bdist_rpm` is customized in `setup.py`/`setup.cfg`)

## Architecture

- **`Config` (`Config.py`)** is a singleton aggregating all configuration. It loads and jsonschema-validates the YAML files from `/etc/pcocc` plus per-user `~/.pcocc/`, and exposes `config.batch`, `config.vnets` (networks), `config.rsets` (resource sets), `config.tpls` (templates). Most modules reach state via `Config()`.
- **`Batch.py`** abstracts the batch environment (Slurm) *and* the distributed key-value store (etcd). Cross-node coordination happens through `read_key`/`write_key`/`atom_update_key` on etcd, not direct RPC. Tests mock this layer (see `tests/conftest.py`).
- **`Cluster.py`** models a virtual cluster: a list of `VM` objects instantiated from `Templates.py` definitions; each VM rank maps onto a batch task rank.
- **`Hypervisor.py`** builds and drives the Qemu command line, monitors the VM, and handles checkpoint/restore, serial console, and the in-VM agent channel.
- **Networks**: `Networks.py` is the factory/config-validation entry; concrete implementations live in `EthNetwork.py` (Open vSwitch L2/L3, NAT, reverse-NAT ssh), `IBNetwork.py`/`HostIBNetwork.py` (Infiniband SR-IOV/pkeys), `BridgedNetwork.py`, `GenPCINetwork.py`, with legacy ones in `DeprecatedNetworks.py`. Low-level netlink/iptables/ovs helpers are in `NetUtils.py`. Resource sets (`Resources.py`) group networks, and templates reference resource sets.
- **`Tbon.py`** implements a TLS/gRPC tree-based overlay network (TreeNode/TreeClient) used to fan out agent commands to thousands of VMs; `Agent.py` plus the generated `agent_pb2*.py` define the command protocol shared with the Go agent.
- **`Image.py` / `ObjectStore.py`** implement the image repository system configured by `repos.yaml`.
- VM templates support inheritance and per-user overrides; image directories store qcow2 revisions (`image_rev` test data shows the layout).

## Testing conventions

- Fixtures live in `tests/conftest.py`. The `config` fixture returns a `pcocc.Config()` with the etcd-backed batch layer replaced by an in-memory dict mock; the `datadir` fixture copies the directory matching the test module's name (e.g. `tests/test_templates/` for `test_templates.py`) into a tmpdir for YAML/test data.
- `conftest.py` also provides `my_cluster`/`fail_cluster` mocks that emulate VM agent command responses for testing `Agent.py` code paths.

## Conventions

- GPLv3; source files carry the CEA copyright header — keep it on new files.
- Modules are CamelCase named after their main class (`Hypervisor.py`, `ObjectStore.py`).
- Errors derive from `PcoccError` (`Error.py`); the CLI catches it centrally in `cmd.py` and turns it into a clean message, so raise rather than print-and-exit.
- Never edit `agent_pb2.py`/`agent_pb2_grpc.py` by hand — change `agent.proto` and run `gen_proto.sh`; mirror protocol changes in the Go agent (`agent/src/agent_protocol`).
