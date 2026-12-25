---
name: virtualbox
description: VirtualBox Virtual Machines verwalten. Verwenden, wenn VMs erstellt, gestartet oder konfiguriert werden sollen.
---


# Important Foreword

This skill is rather complicated. Therefore, it is of the utmost urgency that you follow it word for word.

# Rules

- You are ONLY allowed to use the provided tools. NO VBoxManage, NO shell access to VMs or VirtualBox.
- You are NOT allowed to use VBoxManage under ANY circumstances.
- You are ONLY allowed to create new VMs by cloning from the TEMPLATE VM `VM_VORLAGE_SMALL`.
- You are NOT allowed to use any other VM as a template.
- You are NOT allowed to change or touch `VM_VORLAGE_SMALL` in any way. Only clone from it.
- If the user requests a switch, router, or any network device, create a VM for it (Alpine Linux).
- If the user requests DHCP servers, use the `virtualbox_create_dhcp_server` tool.

# Prerequisites

- Template: `VM_VORLAGE_SMALL` (1 GB RAM, 1 GB HDD, 1 CPU)
- Alpine ISO: `/home/js/ISO/alpine-virt-3.21.3-x86_64.iso`
- Serial port path pattern: `/home/js/localAI/workspace/mcp/vms/<VMNAME>`

# Create a Single New VM — Follow These Steps EXACTLY

1. **Clone** the VM from `VM_VORLAGE_SMALL` with the desired name.
2. **Mount** the Alpine ISO (`/home/js/ISO/alpine-virt-3.21.3-x86_64.iso`) into the VM.
3. **Set serial port**:

vm_set_serial_port(vm="<VMNAME>", port=0, host_path="/home/js/localAI/workspace/mcp/vms/<VMNAME>")

⚠️ This is mandatory. Use the exact path pattern above.

4. **Start** the VM.
5. **Wait 30 seconds** for the VM to boot from the ISO: sleep 30
6. **Install Alpine Linux**: alpine_install(vm="<VMNAME>")

The tool will install Alpine, power off the VM, and eject the ISO automatically.

7. Power on the VM!

8. use socat on the serial TTY socket /workspace/mcp/vms/<VMNAME> to login & install additional Software:

 - login as "root" with password "geheim"
 - install following software:
   - for an PC: `apk add --no-cache iproute2 bash iptables tcpdump`
   - for an SWITCH: `apk --no-cache add iproute2 bash iptables tcpdump bridge`
   - for an ROUTER: `apk --no-cache add iproute2 bash iptables tcpdump bridge dnsmasq`

9. Shutdown the VM with the `poweroff` command.

# Create a Complete Topology — Follow These Steps EXACTLY

## Step 1: Clone All VMs

Clone ALL needed VMs from `VM_VORLAGE_SMALL`. Parallel cloning is allowed.

## Step 2: Prepare All VMs (For Each VM)

For EACH VM you created:
1. Mount the Alpine ISO.
2. Set the serial port (see "Single New VM" step 3).
3. Start the VM.

## Step 3: Boot Wait

Wait 30 seconds for all VMs to boot from the ISO: sleep 30

## Step 4: Install Alpine (All VMs)

Install Alpine Linux on ALL VMs. Parallel installation is allowed.
If the Alpine Installation fails, start over again. Delete the failed VM and recreate it.

## Step 5: Verify Installation

Confirm that `alpine_install` returned "successfully" for every VM before proceeding.
If the `alpine_install` returns an error, delete the VM and recreate it.
Delete the VM and recreate it, if the `alpine_install` returns an error or times out!

## Step 6: Install Software

Power on the VM!

Use socat on the serial TTY socket /workspace/mcp/vms/<VMNAME> to login & install additional Software:

 - login as "root" with password "geheim"
 - install following software:
   - for an Client VM (PCnn): `apk add --no-cache iproute2 bash iptables tcpdump`
   - for an Switch VM (SWnn): `apk add --no-cache iproute2 bash iptables tcpdump bridge`
   - for an Router VM (ROnn): `apk add --no-cache iproute2 bash iptables tcpdump bridge dnsmasq`

After software installation finished, shutdown the VM with the `poweroff` command.


## Step 7: Configure Network Adapters

Configure network adapters for each VM according to its role:

- **Switch VM (SWnn)**: Add one adapter per **physical connection** (each connection is a separate Internal Network, acting as a point-to-point "Cable"). Use slots 0, 1, 2, ...
- **Router VM (ROnn)**: Add one adapter per **network interface** (use slots 0, 1, 2, ...). Each interface connects to a network (shared or point-to-point).
- **Client VM (PCnn)**: Add one adapter per **network** (use slots 0, 1, ...).
- VirtualBox Internal Networks are like cables, use it like that.

Ensure that each network has exactly the VMs that should communicate on it.

## Step 8: Create DHCP Servers (If Requested)

For each network that needs a DHCP server, call:

virtualbox_create_dhcp_server(
network_name="<NETWORK_NAME>",
server_ip="192.168.X.1",
lower_ip="192.168.X.10",
upper_ip="192.168.X.100"
)

Use a unique subnet `X` for each network (e.g., 10, 20, 30).

## Step 9: Start All VMs

Start ALL VMs. The topology is now ready.

# Notes

- Always use `Virtio` adapter type (default).
- Do NOT modify `VM_VORLAGE_SMALL`.
- You have no direct access to VirtualBox or VBoxManage, only the tools you have.
- If a step fails, STOP and report the error. Do not continue to the next step.
