# PCOCC Code Relations Diagram

This document provides visual representations of the relationships between code components in the PCOCC (Private Cloud On a Compute Cluster) project.

## Table of Contents
- [High-Level Architecture](#high-level-architecture)
- [Module Dependencies](#module-dependencies)
- [Network Layer](#network-layer)
- [Agent Communication Layer](#agent-communication-layer)
- [Data Flow](#data-flow)
- [CLI Command Structure](#cli-command-structure)

---

## High-Level Architecture

```mermaid
graph TB
    subgraph "User Interface Layer"
        CLI[cmd.py<br/>CLI Interface]
    end

    subgraph "Core Management Layer"
        CONFIG[Config.py<br/>Configuration Singleton]
        CLUSTER[Cluster.py<br/>VM & Cluster Management]
        HYPERVISOR[Hypervisor.py<br/>QEMU/KVM Lifecycle]
        BATCH[Batch.py<br/>Slurm Integration]
    end

    subgraph "Resource Layer"
        TEMPLATES[Templates.py<br/>VM Templates]
        RESOURCES[Resources.py<br/>Resource Sets]
        IMAGE[Image.py<br/>Image Manager]
        OBJSTORE[ObjectStore.py<br/>Storage Backend]
    end

    subgraph "Network Layer"
        NETWORKS[Networks.py<br/>Network Registry]
        ETHNET[EthNetwork.py<br/>Ethernet]
        BRIDGED[BridgedNetwork.py<br/>Bridged]
        IBNET[IBNetwork.py<br/>InfiniBand]
        HOSTIB[HostIBNetwork.py<br/>Host IB]
        GENPCI[GenPCINetwork.py<br/>PCI Passthrough]
        NETUTILS[NetUtils.py<br/>Network Utilities]
    end

    subgraph "Communication Layer"
        AGENT[Agent.py<br/>RPC Framework]
        TBON[Tbon.py<br/>Tree Overlay Network]
        GRPC[agent_pb2_grpc.py<br/>gRPC Stubs]
        PROTO[agent_pb2.py<br/>Protobuf Messages]
    end

    subgraph "External Services"
        ETCD[(etcd<br/>Key-Value Store)]
        SLURM[Slurm<br/>Batch Scheduler]
        QEMU[QEMU/KVM<br/>Hypervisor]
        GOAGENT[Go Agent<br/>pcocc-agent]
    end

    CLI --> CONFIG
    CLI --> CLUSTER
    CLI --> HYPERVISOR
    CLI --> AGENT

    CONFIG --> NETWORKS
    CONFIG --> TEMPLATES
    CONFIG --> RESOURCES
    CONFIG --> IMAGE

    CLUSTER --> CONFIG
    CLUSTER --> HYPERVISOR
    CLUSTER --> BATCH
    CLUSTER --> TBON

    HYPERVISOR --> TEMPLATES
    HYPERVISOR --> BATCH
    HYPERVISOR --> AGENT

    BATCH --> TBON
    BATCH --> CONFIG
    BATCH --> ETCD
    BATCH --> SLURM

    NETWORKS --> ETHNET
    NETWORKS --> BRIDGED
    NETWORKS --> IBNET
    NETWORKS --> HOSTIB
    NETWORKS --> GENPCI

    ETHNET --> NETUTILS
    BRIDGED --> NETUTILS
    IBNET --> NETUTILS

    IMAGE --> OBJSTORE

    AGENT --> GRPC
    AGENT --> PROTO
    TBON --> GRPC

    TBON --> GOAGENT
    HYPERVISOR --> QEMU
```

---

## Module Dependencies

```mermaid
graph LR
    subgraph "Singleton Pattern"
        SINGLETON[Singleton.py]
        CONFIG[Config.py]
        SINGLETON --> CONFIG
    end

    subgraph "Error Handling"
        ERROR[Error.py]
    end

    subgraph "Core Modules"
        CLUSTER[Cluster.py]
        HYPERVISOR[Hypervisor.py]
        BATCH[Batch.py]
        TEMPLATES[Templates.py]
        RESOURCES[Resources.py]
    end

    subgraph "Utilities"
        MISC[Misc.py]
        BACKPORTS[Backports.py]
        PLOT[Plot.py]
    end

    CONFIG --> NETWORKS
    CONFIG --> TEMPLATES
    CONFIG --> RESOURCES
    CONFIG --> IMAGE
    CONFIG --> ERROR

    CLUSTER --> CONFIG
    CLUSTER --> HYPERVISOR
    CLUSTER --> BATCH
    CLUSTER --> TBON
    CLUSTER --> TEMPLATES
    CLUSTER --> ERROR

    HYPERVISOR --> CONFIG
    HYPERVISOR --> TEMPLATES
    HYPERVISOR --> BATCH
    HYPERVISOR --> MISC
    HYPERVISOR --> AGENT
    HYPERVISOR --> ERROR

    BATCH --> CONFIG
    BATCH --> TBON
    BATCH --> MISC
    BATCH --> ERROR

    AGENT --> PROTO
    AGENT --> GRPC
    AGENT --> MISC
    AGENT --> ERROR

    TBON --> CONFIG
    TBON --> GRPC
    TBON --> ERROR

    subgraph "gRPC Layer"
        AGENT[Agent.py]
        TBON[Tbon.py]
        PROTO[agent_pb2.py]
        GRPC[agent_pb2_grpc.py]
    end

    subgraph "Network Modules"
        NETWORKS[Networks.py]
        NETUTILS[NetUtils.py]
    end

    subgraph "Image Management"
        IMAGE[Image.py]
        OBJSTORE[ObjectStore.py]
    end

    NETWORKS --> NETUTILS
    NETWORKS --> ERROR
    IMAGE --> OBJSTORE
    IMAGE --> ERROR
```

---

## Network Layer

```mermaid
classDiagram
    class VNetwork {
        <<abstract>>
        +alloc_node_resources()
        +free_node_resources()
        +load_node_config()
        +dump_node_config()
        +get_net_id()
    }

    class VNetworkClass {
        <<metaclass>>
        +_networks: dict
        +register()
    }

    class VEthNetwork {
        +type: "ethernet"
        +alloc_node_resources()
        +free_node_resources()
        +_setup_tap()
        +_cleanup_tap()
    }

    class VBridgedNetwork {
        +type: "bridged"
        +host_if: string
        +alloc_node_resources()
        +free_node_resources()
    }

    class VIBNetwork {
        +type: "infiniband"
        +alloc_node_resources()
        +free_node_resources()
        +_setup_vfio()
    }

    class VHostIBNetwork {
        +type: "host-infiniband"
        +alloc_node_resources()
        +_passthrough_device()
    }

    class VGenericPCI {
        +type: "generic-pci"
        +alloc_node_resources()
        +_bind_vfio()
    }

    class NetUtils {
        +gen_mac_addr()
        +ovs_add_bridge()
        +ovs_del_bridge()
        +create_tap()
        +delete_tap()
        +create_veth()
        +ip_from_hwaddr()
        +bind_vfio()
    }

    VNetwork <|-- VEthNetwork
    VNetwork <|-- VBridgedNetwork
    VNetwork <|-- VIBNetwork
    VIBNetwork <|-- VHostIBNetwork
    VNetwork <|-- VGenericPCI

    VNetworkClass ..> VNetwork : creates

    VEthNetwork --> NetUtils : uses
    VBridgedNetwork --> NetUtils : uses
    VIBNetwork --> NetUtils : uses
    VGenericPCI --> NetUtils : uses
```

---

## Agent Communication Layer

```mermaid
sequenceDiagram
    participant CLI as cmd.py
    participant Agent as Agent.py
    participant TBON as Tbon.py
    participant gRPC as gRPC Channel
    participant GoAgent as pcocc-agent (Go)
    participant VM as Virtual Machine

    CLI->>Agent: Execute command (e.g., run, exec)
    Agent->>Agent: Create AgentCommand instance
    Agent->>TBON: Send via tree structure
    TBON->>TBON: Build routing path
    TBON->>gRPC: route_command() / route_stream()
    gRPC->>GoAgent: Protobuf message
    GoAgent->>VM: Execute operation
    VM-->>GoAgent: Result
    GoAgent-->>gRPC: Response protobuf
    gRPC-->>TBON: Aggregate responses
    TBON-->>Agent: Return results
    Agent-->>CLI: Display to user
```

### Agent Command Registration

```mermaid
classDiagram
    class AgentCommand {
        <<abstract>>
        +agent: RemoteAgent
        +cmdType: string
        +reqType: protobuf
        +repType: protobuf
        +run()
        +validate_resp()
    }

    class AgentCommandClass {
        <<metaclass>>
        +_commands: dict
        +register_command()
    }

    class ExecCommand {
        +cmdType: EXEC
        +reqType: ExecRequest
        +repType: ExecReply
        +run()
    }

    class WriteFileCommand {
        +cmdType: WRITEFILE
        +reqType: WriteFileRequest
        +repType: GenericReply
        +run()
    }

    class FreezeCommand {
        +cmdType: FREEZE
        +reqType: GenericRequest
        +repType: GenericReply
        +run()
    }

    class MonitorCmdCommand {
        +cmdType: MONITOR_CMD
        +reqType: MonitorCmdRequest
        +repType: MonitorCmdReply
        +run()
    }

    AgentCommandClass ..> AgentCommand : creates
    AgentCommand <|-- ExecCommand
    AgentCommand <|-- WriteFileCommand
    AgentCommand <|-- FreezeCommand
    AgentCommand <|-- MonitorCmdCommand
```

---

## Data Flow

```mermaid
flowchart TB
    subgraph "User Input"
        CMD[pcocc command]
    end

    subgraph "Configuration Loading"
        BATCH_YAML[batch.yaml]
        NETWORKS_YAML[networks.yaml]
        RESOURCES_YAML[resources.yaml]
        TEMPLATES_YAML[templates.yaml]
        REPOS_YAML[repos.yaml]
    end

    subgraph "Config Singleton"
        CONFIG[Config.py]
    end

    subgraph "Batch System"
        SLURM[Slurm Scheduler]
        ETCD[(etcd)]
    end

    subgraph "Cluster Management"
        CLUSTER[Cluster.py]
        VM1[VM 0]
        VM2[VM 1]
        VMN[VM n]
    end

    subgraph "Hypervisor Layer"
        QEMU1[QEMU Process]
        QEMU2[QEMU Process]
        QEMUN[QEMU Process]
    end

    subgraph "Network Infrastructure"
        OVS[OVS Bridge]
        TAP1[TAP Device]
        TAP2[TAP Device]
        TAPN[TAP Device]
    end

    CMD --> CONFIG
    BATCH_YAML --> CONFIG
    NETWORKS_YAML --> CONFIG
    RESOURCES_YAML --> CONFIG
    TEMPLATES_YAML --> CONFIG
    REPOS_YAML --> CONFIG

    CONFIG --> CLUSTER
    CONFIG --> SLURM

    SLURM --> ETCD
    CLUSTER --> ETCD

    CLUSTER --> VM1
    CLUSTER --> VM2
    CLUSTER --> VMN

    VM1 --> QEMU1
    VM2 --> QEMU2
    VMN --> QEMUN

    QEMU1 --> TAP1
    QEMU2 --> TAP2
    QEMUN --> TAPN

    TAP1 --> OVS
    TAP2 --> OVS
    TAPN --> OVS
```

---

## CLI Command Structure

```mermaid
graph TB
    subgraph "Main CLI"
        PCOCC[pcocc]
    end

    subgraph "Cluster Lifecycle"
        BATCH[batch]
        ALLOC[alloc]
        LAUNCHER[launcher]
        PS[ps]
    end

    subgraph "VM Interaction"
        EXEC[exec]
        SSH[ssh]
        SCP[scp]
        CONSOLE[console]
        DISPLAY[display]
        NC[nc]
    end

    subgraph "VM Management"
        SAVE[save]
        RESET[reset]
        MONITOR[monitor-cmd]
        DUMP[dump]
        CKPT[ckpt]
    end

    subgraph "Agent Commands"
        RUN[run]
        ATTACH[attach]
        WRITEFILE[writefile]
        FREEZE[freeze]
        THAW[thaw]
        LISTEXEC[listexec]
        PING[ping]
    end

    subgraph "Template Management"
        TEMPLATE[template]
        TLIST[list]
        TSHOW[show]
    end

    subgraph "Image Management"
        IMAGE[image]
        IMPORT[import]
        DELETE[delete]
        RESIZE[resize]
        EXPORT[export]
        COPY[copy]
        ISHOW[show]
        ILIST[list]
    end

    subgraph "Repository Management"
        REPO[image-repo]
        RLIST[list]
        GC[gc]
    end

    subgraph "Internal Commands"
        INTERNAL[internal]
        SETUP[setup]
        IRUN[run]
        PKEYD[pkeyd]
    end

    PCOCC --> BATCH
    PCOCC --> ALLOC
    PCOCC --> LAUNCHER
    PCOCC --> PS

    PCOCC --> EXEC
    PCOCC --> SSH
    PCOCC --> SCP
    PCOCC --> CONSOLE
    PCOCC --> DISPLAY
    PCOCC --> NC

    PCOCC --> SAVE
    PCOCC --> RESET
    PCOCC --> MONITOR
    PCOCC --> DUMP
    PCOCC --> CKPT

    PCOCC --> RUN
    PCOCC --> ATTACH
    PCOCC --> WRITEFILE
    PCOCC --> FREEZE
    PCOCC --> THAW
    PCOCC --> LISTEXEC
    PCOCC --> PING

    PCOCC --> TEMPLATE
    TEMPLATE --> TLIST
    TEMPLATE --> TSHOW

    PCOCC --> IMAGE
    IMAGE --> IMPORT
    IMAGE --> DELETE
    IMAGE --> RESIZE
    IMAGE --> EXPORT
    IMAGE --> COPY
    IMAGE --> ISHOW
    IMAGE --> ILIST

    PCOCC --> REPO
    REPO --> RLIST
    REPO --> GC

    PCOCC --> INTERNAL
    INTERNAL --> SETUP
    INTERNAL --> IRUN
    INTERNAL --> PKEYD
```

---

## File Structure Overview

```mermaid
graph TB
    subgraph "Root Directory"
        ROOT[pcocc/]
    end

    subgraph "Main Package"
        LIB[lib/pcocc/]

        subgraph "Core"
            CONFIG_PY[Config.py]
            CLUSTER_PY[Cluster.py]
            HYPERVISOR_PY[Hypervisor.py]
            BATCH_PY[Batch.py]
        end

        subgraph "Network"
            NETWORKS_PY[Networks.py]
            ETHNET_PY[EthNetwork.py]
            BRIDGED_PY[BridgedNetwork.py]
            IBNET_PY[IBNetwork.py]
            HOSTIB_PY[HostIBNetwork.py]
            GENPCI_PY[GenPCINetwork.py]
            NETUTILS_PY[NetUtils.py]
        end

        subgraph "Agent/Communication"
            AGENT_PY[Agent.py]
            TBON_PY[Tbon.py]
            AGENT_PB2[agent_pb2.py]
            AGENT_GRPC[agent_pb2_grpc.py]
            AGENT_PROTO[agent.proto]
        end

        subgraph "Resources"
            TEMPLATES_PY[Templates.py]
            RESOURCES_PY[Resources.py]
            IMAGE_PY[Image.py]
            OBJSTORE_PY[ObjectStore.py]
        end

        subgraph "Utilities"
            MISC_PY[Misc.py]
            ERROR_PY[Error.py]
            SINGLETON_PY[Singleton.py]
            BACKPORTS_PY[Backports.py]
        end

        subgraph "CLI"
            SCRIPTS[scripts/]
            CMD_PY[cmd.py]
            CLICK[click/]
        end
    end

    subgraph "Go Agent"
        AGENT_DIR[agent/]
        PCOCC_AGENT[pcocc-agent.go]
        COMMAND_GO[command/command.go]
        SERIAL_GO[serial/serial.go]
    end

    subgraph "Configuration"
        CONFS[confs/]
        BATCH_YAML[batch.yaml]
        NETWORKS_YAML[networks.yaml]
        RESOURCES_YAML[resources.yaml]
        TEMPLATES_YAML[templates.yaml]
        REPOS_YAML[repos.yaml]
    end

    subgraph "Tests"
        TESTS[tests/]
    end

    subgraph "Documentation"
        DOCS[docs/]
    end

    ROOT --> LIB
    ROOT --> AGENT_DIR
    ROOT --> CONFS
    ROOT --> TESTS
    ROOT --> DOCS

    LIB --> CONFIG_PY
    LIB --> CLUSTER_PY
    LIB --> HYPERVISOR_PY
    LIB --> BATCH_PY
    LIB --> NETWORKS_PY
    LIB --> ETHNET_PY
    LIB --> AGENT_PY
    LIB --> TBON_PY
    LIB --> TEMPLATES_PY
    LIB --> RESOURCES_PY
    LIB --> IMAGE_PY
    LIB --> MISC_PY
    LIB --> ERROR_PY
    LIB --> SCRIPTS

    SCRIPTS --> CMD_PY
    SCRIPTS --> CLICK

    AGENT_DIR --> PCOCC_AGENT

    CONFS --> BATCH_YAML
    CONFS --> NETWORKS_YAML
    CONFS --> RESOURCES_YAML
    CONFS --> TEMPLATES_YAML
    CONFS --> REPOS_YAML
```

---

## Design Patterns

```mermaid
graph TB
    subgraph "Singleton Pattern"
        direction TB
        S_META[Singleton Metaclass]
        S_CONFIG[Config Instance]
        S_META -->|creates single| S_CONFIG
    end

    subgraph "Factory + Registry Pattern"
        direction TB
        F_META[VNetworkClass Metaclass]
        F_REG[Network Registry]
        F_ETH[VEthNetwork]
        F_BRIDGE[VBridgedNetwork]
        F_IB[VIBNetwork]

        F_META -->|registers| F_REG
        F_REG -->|creates| F_ETH
        F_REG -->|creates| F_BRIDGE
        F_REG -->|creates| F_IB
    end

    subgraph "Command Pattern"
        direction TB
        C_BASE[AgentCommand]
        C_EXEC[ExecCommand]
        C_WRITE[WriteFileCommand]
        C_FREEZE[FreezeCommand]

        C_BASE --> C_EXEC
        C_BASE --> C_WRITE
        C_BASE --> C_FREEZE
    end

    subgraph "Tree Overlay Pattern"
        direction TB
        T_ROOT[Root Node]
        T_L1A[Level 1 Node A]
        T_L1B[Level 1 Node B]
        T_L2A[Leaf Node 1]
        T_L2B[Leaf Node 2]
        T_L2C[Leaf Node 3]
        T_L2D[Leaf Node 4]

        T_ROOT --> T_L1A
        T_ROOT --> T_L1B
        T_L1A --> T_L2A
        T_L1A --> T_L2B
        T_L1B --> T_L2C
        T_L1B --> T_L2D
    end
```

---

## Legend

| Symbol | Meaning |
|--------|---------|
| Rectangle | Module/Component |
| Cylinder | Database/Storage |
| Arrow | Dependency/Data Flow |
| Dashed Arrow | Interface Implementation |
| Subgraph | Logical Grouping |

---

*Generated for PCOCC codebase analysis*
