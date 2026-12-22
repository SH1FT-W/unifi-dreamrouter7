# Changelog

## Unreleased

## 26.12.7 – 22.12.2026

- Fixed: Removing the router left three files behind (`.storage/udr7.*`: the seen MAC addresses, the saved port settings and the list of product pictures), and a notice about a changed certificate stayed under Repairs. All of it now goes with the router.

## 26.12.6 – 22.12.2026

- Changed: The automatic speed test runs once a day for a newly added router instead of every hour, because each test uses real data. Routers that are already set up keep their interval.
- Changed: A WiFi network, rule, policy, filter, VPN, port or device renamed in UniFi Network takes its new name in Home Assistant without a reload. Entity IDs stay, a name you set yourself is kept.
- Changed: Configure refuses a typed client that is no MAC address, for example the name of a phone. Before, it was saved and got a device that never came home.
- Fixed: The device page shows the new firmware after an update of the router, an access point or a switch. Before, the old version stayed until the integration was reloaded.

## 26.12.5 – 22.12.2026

- Fixed: After a rejected login the integration no longer tries the same password again with every action, automation and parallel request (up to eight times within one update). It waits for the new password, or 15 minutes, so the router does not lock the account.
- Fixed: When the router answers "too many logins" (HTTP 429), the integration waits a minute before it tries again, longer each time, instead of every 15 seconds. The same goes for a session that is not accepted while the Network app starts.
- Added: Setup, re-authenticating and Reconfigure say when the account asks for a second factor and when the router is refusing logins for a while. Both used to read "The router does not answer".
- Fixed: Switching several ports, PoE outputs or transmit powers of one device within ten seconds, for example in a script, no longer undoes the change before. Each command writes the whole port or radio list, and it was built from the state before the first change.
- Fixed: Switches for WiFi, firewall rules, policies, filters, VPN, UPnP, ports, PoE, locate and internet access of clients, the transmit power and the night mode times show their new state right away, like the LEDs already did. Before, a second change within ten seconds snapped back in the dashboard until the next refresh.
- Fixed: A change sent while an update was running could show the old state for up to a minute.
- Fixed: When only one part of an update fails, for example a timeout while reading the firewall rules, its entities keep their last values for up to two updates instead of turning unavailable right away. Until now this only covered the update as a whole.
- Fixed: The diagnostics download also leaves out the router's name, network names of ports, name servers, gateways and every IP or MAC address inside other texts such as the last error.

## 26.12.4 – 20.12.2026

- Fixed: A client typed into Configure by its MAC address with dashes, for example `AA-BB-CC-DD-EE-FF` as Windows shows it, is now tracked. Before, it got entities that never matched a client of the router and stayed away. Typed addresses are now stored as UniFi reports them.
- Changed: An action such as Block client says that the Dream Router is not connected when it is not loaded (unreachable at startup, failed login), instead of asking to choose a router when there is only one.
- Changed: The Clients option explains that a client missing from the list can be typed in by its MAC address.
- Changed: README and project page show what is new in 26.12.

## 26.12.3 – 20.12.2026

- Fixed: A port in the host field, for example `192.168.1.1:8443`, is now also used when the integration reads the router's certificate at setup. Before, it always read the certificate from port 443, so setup failed with "The router does not answer" for a router behind another port.
- Added: French, Dutch, Spanish and Italian translations.

## 26.12.2 – 20.12.2026

- Fixed: Setup and Reconfigure accept the router address as copied from the browser, for example `https://192.168.1.1/` or a link to the Network dashboard. Before, the scheme and path were kept and setup failed with "The router does not answer".
- Changed: Re-authenticating and Reconfigure explain their fields like the first setup does.

## 26.12.1 – 03.12.2026

- Compatibility: ready for Home Assistant 2026.12. Re-authenticating, reconfiguring or adding the router again under a new address saves the new data and leaves the reload to the integration itself, so it no longer logs "has an update listener and should use it for scheduling a reload" and the entry reloads once instead of twice. An entry that is not running, for example after a failed login, is still started again right away.
- Compatibility: device information is built the way Home Assistant 2026.12 expects, so it no longer logs deprecation warnings about device infos being dataclasses (they would stop working in Home Assistant 2027.12).

## 26.11.10 – 26.11.2026

- Fixed: A single slow or failed poll (a timeout, or HTTP 502/503 while UniFi OS is busy) no longer makes every entity unavailable for 15 to 20 seconds. The last values stay until three polls in a row fail, so automations on state changes (such as a WAN IP change) no longer fire on these blips. Refs #4
- Fixed: A restart of the Network app (for example for its update) no longer counts as an internet outage. Right after it starts, the app reports the internet as down until its first check. A status that is not ok now counts only if it lasts more than two minutes after the router answers again, then from its first poll. Refs #4
- Fixed: A timeout is logged as "cannot connect: TimeoutError" instead of "cannot connect: " with an empty reason. Refs #4

## 26.11.9 – 10.11.2026

- Fixed: Access points and switches that report no LED setting at all (seen on a U7 Pro Wall) had no status LED light. They now get it, following the site setting until it is changed.

## 26.11.8 – 05.11.2026

- Fixed: The automatic speed test did not run when Home Assistant restarted or the integration reloaded more often than the interval, because each start began the interval again. It now counts from the router's last speed test and runs within five minutes once that is older than the interval.
- Fixed: Speed test download, upload and ping show unknown instead of 0 while the router has no result, for example after a reboot.
- Fixed: The display light shows its new state right away, like the status LEDs. Before, the toggle snapped back for several seconds after switching.

## 26.11.7 – 05.11.2026

- Fixed: The status LED of the Dream Router itself can be turned off again. It is a UniFi OS setting (like the display), and the Network app setting the integration used is stored but never reaches the router's own LED. Access points and switches keep the Network app setting.
- Fixed: Status LEDs show their new state right away. Before, Home Assistant only showed it after the next full refresh, several seconds later and up to 10 seconds after an earlier command, so the toggle snapped back meanwhile.

## 26.11.6 – 05.11.2026

- README and project page: new layout, shorter and easier to scan, with one table at the core.

## 26.11.5 – 05.11.2026

- Changed: The update entities name their software: "UniFi OS" for the router's firmware and "UniFi Network" for the Network app. Home Assistant's update list shows it next to the version, so the router's firmware update is no longer mistaken for the update of this integration, which has nearly the same name.

## 26.11.4 – 05.11.2026

- Fixed: Install on the Dream Router firmware update did nothing when the update came from UniFi OS only. The Network app does not always offer the router's own firmware and silently ignored the install command, so no error showed up. The router's firmware now installs through UniFi OS in that case.

## 26.11.3 – 04.11.2026

- Changed: The WiFi password entity is write-only. It sets a new password but no longer shows the current one as its state, so the password is not visible to every Home Assistant user and is not written into the history (Marketplace review, hacs/default#13238). To share the network, use the QR code image entity.
- Fixed: Configure opens even when the router was unreachable at startup or setup failed. It then offers the stored client selection only, so options like Verify certificate can be changed to get the setup working.

## 26.11.2 – 03.11.2026

- Fixed: The integration now logs in to UniFi OS on its own HTTP session without cookies instead of Home Assistant's shared one. With the router set up by host name (for example `unifi.local`), the login cookie landed in the shared session, so adding, re-authenticating or reconfiguring with another account could silently swap the session of the running integration. Sessions used while setting up are released afterwards.

## 26.11.1 – 02.11.2026

- New: event "New device connected" fires the first time a device with an unknown MAC address joins, with name, hostname, vendor, WiFi name, IP, network and whether the address is private (randomized). Devices already known at the first start do not fire, the list of seen addresses survives restarts. WiFi only by default; an option also includes devices connected by cable.
- New: sensors "Internet outages today" and "Last internet outage" (start, end and duration) from the router's internet status. Outages survive restarts.
- New: "Internet latency" has the 24 hour average of the router's monitors as an attribute, "VPN clients" the totals of the VPN servers (inactive, received and sent bytes).
- Fixed: the WiFi QR code image is now built outside Home Assistant's event loop, also when it is rebuilt after the WiFi name or password changed, so building it no longer briefly blocks Home Assistant.

## 26.10.4 – 31.10.2026

- Fixed: with Home Assistant 2026.11 the presence trackers of newly chosen clients are added enabled again. Home Assistant now adds new network trackers disabled by default, but these clients are picked on purpose.
- Compatibility: ready for Home Assistant 2026.11, where client trackers use the integration's own client device and a too short WiFi password is reported as a validation error.

## 26.10.3 – 23.10.2026

- Fixed: "Speed test in progress" no longer stays on after a finished test when the router reports the last run as "Success", so the automatic speed test runs again ([#1](https://github.com/SH1FT-W/unifi-dreamrouter7/issues/1)).
- Fixed: the status LED light is also created for devices whose LED setting was never changed (no `led_override` in the device record); it then shows the site default as on ([#2](https://github.com/SH1FT-W/unifi-dreamrouter7/issues/2)).

## 26.10.2 – 22.10.2026

- Fixed: the "Started" sensors of the router, access points and switches (and "Connected since" of clients) no longer jump back and forth by a minute every few seconds and flood the logbook. The time only changes on a real restart or reconnect.
- Fixed: the presence tracker of a chosen client could be added disabled when Home Assistant set it up before the client's device existed.

## 26.10.1 – 22.10.2026

First release.

- Dream Router 7 as the main device, access points and switches as devices under it, chosen clients with a device each.
- Network values like the UniFi Network dashboard: throughput, clients, internet quality, public IP, provider, speed test with automatic test and contract comparison (taken over from UniFi Network Plus, same entity IDs).
- Switches for WiFi networks, firewall policies, traffic rules and routes, port forwards, content filters, Policy Engine policies, VPN servers and clients, UPnP, ports, PoE, locate and client internet access.
- WiFi password as text and WiFi QR code as image, status LED as a light (color and brightness on devices with an LED ring), transmit power per band.
- The router's display as a light with its brightness and the night mode start and end.
- Critical events of the last 24 hours.
- Product pictures of every device on its firmware update and online entities.
- Restart, PoE power cycle, reconnect, firmware updates for every device and the UniFi Network app.
- Actions to block, unblock and reconnect any client and to authorize guests.
- Discovered through Home Assistant's DHCP discovery, certificate pinning with a repair, diagnostics, English and German.
