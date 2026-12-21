# Troubleshooting

## Password rejected

S9 Tools asks for the **Linux account password**, not the Android PIN, SIM PIN
or Wi-Fi password. There is no password shared by all installations.

1. Use **Show password** to check capitalization, keyboard layout, symbols and
   accidental spaces. Clear the field before trying again.
2. If necessary, check the account in Kitty:

   ```bash
   whoami
   sudo -k
   sudo -v
   ```

   Terminal password input displays no characters or stars; that is normal.
   If `sudo -v` succeeds but S9 Tools fails, report the S9 Tools log and version.
   Sudo may cache authorization afterwards; use `sudo -k` again if you need
   to force the next S9 Tools password request.
3. **“Not in the sudoers file”** is an account-permission problem, not an
   incorrect password. Use the administrator account configured during setup.
   Do not solve it by granting unrestricted passwordless sudo.

**Forgotten password:** preserve the card and its data. Resetting it requires
an existing administrator/root environment with write access to the installed
Linux filesystem. If you already have a root shell **inside that installed
Denial system**, `passwd your_linux_username` sets a new password; replace the
username with the actual account name. Running `passwd` in TWRP without the
correct mounted root/chroot does not reset the Denial account.

Some older TWRP kernels cannot mount this image's ext4 filesystem read-write
and report `unsupported optional features (10000)` or `Invalid argument`.
That is not evidence that the password is wrong or the card needs formatting.
Do not change ext4 feature flags or format Android `/data` to work around it.

## Keyboard missing in the S9 Tools password dialog

1. Open **S9 Tools from the application launcher** after booting Public Preview 1.
2. Tap directly inside the password field to activate text input.
3. If the system keyboard stays hidden, select **Touch keyboard** in the dialog.
   It includes lowercase, uppercase, digits, symbols, Space and Backspace.
   Use the normal keyboard or paste for characters outside its ASCII layout.
4. **Cancel** closes the request without running the administrator action.

If you see the older standalone PolicyKit prompt instead, close it and reopen
the updated S9 Tools. Its log header should show **S9 Tools 0.5.0**. Legacy CLI
shortcuts and other applications may still use their own authentication UI;
the new dialog does not replace every system password prompt.

If S9 Tools opens its dependency setup helper instead of the GUI, finish that
setup with an internet connection first. GTK4, libadwaita and Python GI are
required for the native dialog.

## Boot stops at “No identified DENIAL_S9 ext4 root found”

- The boot `.img` is not the operating-system image. First-time users must
  **write the original microSD `.img.gz` as a disk image**, not copy it onto a
  normal FAT volume. See the first-install guide.
- Insert the prepared card before rebooting. The expected root partition is
  labelled `DENIAL_S9` and contains the S9 image's systemd and marker files.
- A blank card, a generic Arch image or only the boot file is insufficient.
  Recheck the download checksum and image-writer verification before rewriting.

## Windows asks to format a volume after writing the card

Cancel. The image contains a Linux partition that Windows may not recognize.
Multiple volumes on the same card are expected. Safely eject the whole card;
do not format the Linux volume or the phone's internal storage.

## Mobile data does not connect

1. Confirm the SIM is present and unlocked. Connect Wi-Fi first if packages
   need downloading.
2. If the WWAN plugin is missing, use **Install network support**. It restarts
   NetworkManager, so reconnect Wi-Fi if needed.
3. Try **Connect mobile data**. If automatic configuration fails, use
   **Edit carrier and APN** and create a manual profile with your carrier's
   published APN and authentication settings. MVNOs may need different values.
4. Collect **Network diagnostics** if registration or connection still fails.
   Do not assume another operator's APN will work with your SIM.

## USB tethering: no adapter or no internet on the PC

- Tethering is off by default. Use a data-capable cable, connect the PC and
  select **Turn USB tethering on**. It also needs working internet on the S9.
- If Windows sees a USB network adapter but retains an old IP address, turn
  tethering off/on and renew DHCP for that adapter. In Windows CMD:

  ```bat
  ipconfig
  ipconfig /renew "YOUR_USB_ADAPTER_NAME"
  ```

  Replace the quoted name with the actual USB adapter name, for example
  `Ethernet 14`; the name varies between PCs.
- This profile normally gives the PC `192.168.77.x` with gateway
  `192.168.77.1`. An old `10.77.71.x` address without a gateway is not the
  current sharing configuration. You can test the link with:

  ```bat
  ping 192.168.77.1
  ```

- A successful ping confirms the phone link, not internet access. If the link
  works but internet does not, check the S9's upstream connection and temporarily
  disconnect PC VPN software while diagnosing. Collect Network diagnostics.

## Other common cases

| Symptom | What to do |
|---|---|
| Bluetooth connected, audio still on phone | Start playback, then choose **Use Bluetooth headphones**. |
| USB hub, keyboard or mouse stays off | Connect external power to the hub's PD input and use **Test powered hub for 30 seconds**. Unpowered hubs are not supported by this preview. |
| Keyboard/mouse stops after about 30 seconds | Expected: the bounded hub test restores USB device mode and leaves tethering off. |
| Wi-Fi adapter missing | Verify the correct boot/model and original firmware partitions, then collect Network diagnostics. Do not flash another S9 variant's firmware as a guess. |
| Droidloom apps missing on a fresh installation | The tester's Android apps/data are not included. Complete Droidloom's own setup; see its upstream installation guide. |
| Droidloom apps slow | Close the native browser and other heavy apps before testing again. The S9 has limited RAM; this helped the tested installation. |
| Camera unavailable, recording very slow, GPS without a fix | These are known limitations. Reinstalling this preview does not provide their missing fixes. |

## What to include in an issue

Provide **SM-G9600 model confirmation, boot/S9 Tools version, exact symptom,
reproduction steps and the relevant log** from `~/Downloads/S9Tools`.
For a keyboard problem, say whether the system keyboard, Touch keyboard, or
both failed. Never include the password in a report or screenshot.

Review modem logs before posting: they may contain SIM/equipment identifiers
and network information. Report one reproducible problem per issue.
