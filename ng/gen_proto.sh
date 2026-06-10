#!/bin/bash
# Regenerates the etcd v3 gRPC bindings from the vendored protos into
# src/pcocc/kvstore/proto. Run from the ng/ directory:
#   uv run --group dev ./gen_proto.sh
set -e
cd "$(dirname "$0")"

python -m grpc_tools.protoc \
    --proto_path=protos \
    --python_out=src \
    --grpc_python_out=src \
    --mypy_out=src \
    --mypy_grpc_out=src \
    protos/pcocc/kvstore/proto/kv.proto \
    protos/pcocc/kvstore/proto/auth.proto \
    protos/pcocc/kvstore/proto/rpc.proto \
    protos/pcocc/agent/proto/agent.proto

echo "Generation succeeded"
