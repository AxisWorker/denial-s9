# Denial Mobile on the Galaxy S9

An unofficial, experimental Denial Mobile port for the **Samsung Galaxy S9 SM-G9600 (`starqltechn`)**. The Linux system lives on a microSD card; a matching boot image starts it. Android applications can run through Droidloom after its initial setup.

This repository is for the port's source and build records, installation documentation, troubleshooting, issues, and pull requests. The large installation images are hosted separately on [Google Drive](https://drive.google.com/drive/folders/1DzXBp4tTUD-kv_eAT6BXUwoZziF8Hmnw?usp=sharing). Check filenames and hashes before installing; a folder link alone does not establish which files are present or verified.

## Status

**Public Preview 1** is based on the tested S9 microSD image and includes an updated boot image and S9 Tools 0.5.0. Offline packaging and authentication checks passed. A first installation of this exact release combination, its password dialog on the device, and operation with other carriers have not yet been validated. Treat it as a preview, not a finished daily-driver release.

| Area | Current observation |
| --- | --- |
| Boot, display, touch, Wi-Fi, rotation | Working on the tester's SM-G9600 |
| Speakers, microphones, Bluetooth audio | Working in the tester's setup; Bluetooth output routing may need selection |
| Mobile data | Working with the tested SIM; other carriers and MVNOs need testing |
| USB tethering | Working in the tester's Windows setup; off until activated |
| Droidloom | Play Store and several Android apps ran; speed varies |
| USB keyboard and mouse | Worked with an externally powered hub; unpowered hubs did not work |
| Cameras | Not working |
| GPS | No confirmed outdoor fix yet |
| Screen recording | Very slow in the tester's recording test (~1 FPS) |

WebGL 1 and 2 worked in browser tests. Firefox WebGPU was enabled manually in `about:config`; that does not establish general WebGPU support. Cellular calls, SMS, IMS/VoLTE, and every operator have not been verified. Other Galaxy S9 variants are **outside this port's supported target**.

## Install

For a **first installation**, obtain both the clean, original S9 V8 microSD `.img.gz` and `Denial-S9-SMG9600-Public-Preview-1-boot.img`. Write the decompressed disk image to the **whole microSD card** with an image writer; this erases that card. Do not copy the archive as a file or accept Windows' offer to format its Linux partition. Back up the phone's current boot partition, then use TWRP **Install → Install Image → Boot** for the matching boot image. Insert the prepared card before rebooting.

For an **existing S9 V8 installation**, preserve the working microSD card and update only the boot image through TWRP. Android `/data` does not need formatting for this boot update. Keep your original boot backup so you can restore it if necessary.

The boot expects a `DENIAL_S9` ext4 root with the port's marker; it is not a standalone operating-system image. Read [FIRST-INSTALL.md](FIRST-INSTALL.md) before writing anything. The clean base image's original filename and SHA-256 still need to be confirmed by the publisher. Do not publish a backup of a used card as a clean image: it can contain accounts and personal data.

## S9 Tools and connectivity

Public Preview 1 presents S9 Tools in English. Its administrator actions use the Linux account's sudo password in a native dialog with a **Touch keyboard** fallback. This does not replace password prompts in other applications. Mobile data uses carrier-independent automatic APN configuration where possible; use the manual carrier/APN editor when needed. USB tethering remains off until explicitly enabled.

For password, input, network, boot, peripheral, and Droidloom problems, see [TROUBLESHOOTING.md](TROUBLESHOOTING.md). The installation and troubleshooting documents should be committed alongside this README so these links work.

## Report an issue or contribute

Before opening an issue, check the known limitations above and the troubleshooting guide. Include the exact **SM-G9600** variant, boot image filename and SHA-256, microSD image version, steps to reproduce, expected and actual results, and relevant S9 Tools or system logs. **Remove passwords, SIM/IMEI identifiers, phone numbers, Wi-Fi credentials, and private account data from logs.** Indicate whether the problem also occurs after a clean reboot. For carrier problems, give the country and operator without sharing SIM secrets.

Pull requests are welcome for reproducible device fixes, documentation, and build improvements. Describe the change, source base and test method, and identify any remaining hardware risks. Keep proprietary firmware, personal backups, credentials and private signing keys out of commits. Include the necessary source and license notices for third-party work.

## Credits and scope

Built on work from [DenialWM](https://github.com/denialwm/denial), [Droidloom](https://github.com/denialwm/droidloom), and the Snapdragon 845 Linux device-port community. This is an independent SM-G9600 preview; upstream project names do not imply their endorsement. Consult the individual upstream projects for their licenses and attribution requirements before redistributing source or binaries.
