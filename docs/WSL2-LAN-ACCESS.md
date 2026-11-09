# Publish the front end to the office LAN (WSL2, TCP 5174)

**This is the one step that must be validated on the front-end PC before go-live.**
Only the office network can test it. Until section 4 passes from a SECOND office PC,
users cannot connect, however healthy everything else looks.

WHY: the front end runs inside WSL2. By default WSL2 sits behind NAT, so a service there
isn't reachable from other PCs on the LAN. The installer does not change this.

SCRIPT: frontend/deploy/offline-install/wsl-lan-expose.ps1. Run everything below from an elevated
PowerShell, signed in as the account that owns the WSL distro (it reads that account's
.wslconfig). The script is written to be re-run safely. -Action Mirrored and -Action RegisterTask
have run on Windows 11 Pro 25H2 with Ubuntu 26.04. -Action PortProxy has not yet run on Windows.
Command used below:   PS = powershell -ExecutionPolicy Bypass -File .\wsl-lan-expose.ps1

It uses WSL's default distro. If yours isn't the default, add -Distro <name> to every command, using
the name from wsl -l -v. The scripts handle Ubuntu 24.04 and 26.04; COMPATIBILITY.md says which has run.
RegisterTask asks for the account's password. When none can be typed, such as over SSH, add
-NoStoredPassword: the task then runs without a saved password, and needs no re-run if it changes.

## 1. WHICH METHOD?

    PS -Action Check

  Windows 11 22H2 or later  -> section 2 (mirrored, preferred)
  Anything older            -> section 3 (portproxy fallback)

## 2. PREFERRED: MIRRORED NETWORKING (Windows 11 22H2+)

  The service becomes reachable directly on the PC's LAN address.

    PS -Action Mirrored
    PS -Action RegisterTask

  What it does:
    %USERPROFILE%\.wslconfig (backed up first):
        [wsl2]
        networkingMode=mirrored
        vmIdleTimeout=-1
        [general]
        instanceIdleTimeout=-1
    Hyper-V firewall, one port only:
        New-NetFirewallHyperVRule -Name <rule> -DisplayName <rule> -Direction Inbound
          -VMCreatorId '{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}' -Protocol TCP -LocalPorts 5174
    Windows Firewall: inbound TCP 5174 from the local subnet.
    Both rules cover every network profile, so a network Windows treats as Public needs no profile
    change. The Hyper-V rule has no source filter, so in mirrored mode don't assume the subnet limit
    applies: when validating, also try the port from a machine outside the subnet.
    Then wsl --shutdown, and restart the distro.

  Do NOT use "Set-NetFirewallHyperVVMSetting ... -DefaultInboundAction Allow". It opens every
  port into WSL, not just 5174.

## 3. FALLBACK: PORTPROXY (older Windows)

    PS -Action PortProxy
    PS -Action RegisterTask

  What it does:
    wsl [-d <distro>] hostname -I        (reads the WSL address)
    netsh interface portproxy add v4tov4 listenport=5174 listenaddress=0.0.0.0
          connectport=5174 connectaddress=<WSL address>
    Windows Firewall: inbound TCP 5174 from the local subnet.
    .wslconfig (backed up first): vmIdleTimeout=-1 and instanceIdleTimeout=-1, then wsl --shutdown.
    Makes sure the IP Helper service (iphlpsvc) runs, since portproxy depends on it.

  THE WSL ADDRESS CAN CHANGE ACROSS RESTARTS, which silently breaks the proxy. The
  scheduled task re-reads it and rewrites the proxy at every startup. If WSL is restarted
  by hand without a reboot, run:  PS -Action Boot

## 4. VALIDATE (REQUIRED)

  Use <PC> = this PC's office LAN address. PS -Action Status lists it. Reserve it in
  DHCP so it doesn't move.

    [ ] ON THIS PC:  PS -Action Status            shows TcpTestSucceeded = True
    [ ] FROM A SECOND OFFICE PC, in PowerShell:
        Test-NetConnection <PC> -Port 5174      TcpTestSucceeded = True
        Test-NetConnection <PC> -Port 8250      TcpTestSucceeded = False  (BFF stays private)
    [ ] FROM THAT PC, a browser at http://<PC>:5174/ shows the sign-in page.
    [ ] SIGN IN and run one question, which proves /api reaches the BFF through the proxy.
    [ ] ON AN USER'S PC: CHECK-IT-WORKS.bat goes green.

  REBOOT TEST, nobody signed in:
    [ ] Restart this PC and don't sign in. Wait 3 minutes.
    [ ] Repeat the second-PC checks. Both must still pass.
    [ ] Leave it idle 30 minutes and check once more, to prove WSL isn't shutting down.

  Record the method used, the Windows build, and the date with your deployment records.

## 5. IF IT FAILS

  Local test fails too    The service is down, not the network. In WSL:
                          systemctl status alis-frontend alis-uiapi
  Local OK, second PC not Firewall or network. Check the network profile and rules
                          (PS -Action Status). A guest or isolated VLAN also blocks this.
  Works, then stops       NAT mode: the address changed; PS -Action Boot, and check the task.
                          Either mode: WSL idled out; check the .wslconfig values.
  Dead after reboot       Check the task ran: Get-ScheduledTaskInfo FrontEnd-WSL-LAN. If the
                          account's password changed, re-run -Action RegisterTask.
  Mirrored breaks WSL     Undo below, then use section 3.

## 6. UNDO

    PS -Action Remove
  To leave mirrored mode, restore the .wslconfig.bak-* file, then:  wsl --shutdown

  Sources: learn.microsoft.com/windows/wsl/networking and /wsl-config, checked 2026-11-05,
  for mirrored mode, the Hyper-V rule, and portproxy. The docs don't cover the idle-timeout
  behaviour across a logoff or iphlpsvc, which is why the reboot test is required.
