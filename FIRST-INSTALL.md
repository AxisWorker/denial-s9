# First installation — SM-G9600 / starqltechn

Two files are required:

1. The original, unmodified **Denial S9 V8 microSD `.img.gz`** distributed
   before the tester created accounts, installed apps or used the card.
2. **Denial-S9-SMG9600-Public-Preview-1-boot.img**.

The gzip disk image is the operating system and partition layout for the
microSD. The boot image starts that system and applies the current S9
integration update to the identified card on its first boot.

Do not substitute a backup of an actively used card. Such a backup may include
accounts, password hashes, browser sessions, Wi-Fi credentials, app data and
Android container contents. The tester's used card is not a release image.

## Before starting

- Confirm the phone is **Samsung Galaxy S9 SM-G9600, starqltechn**.
- Have an unlocked bootloader, working TWRP and a backup of the original boot.
- Back up the microSD. Writing the disk image replaces the card's partitions.
- The card must be large enough for the complete uncompressed base image.
  Check the image writer's reported required capacity, not the gzip file size.
- Keep the required original Samsung firmware partitions present.

## 1. Write the original base image to the microSD

Use a disk-image writer that supports `.img.gz`, or decompress it to `.img`
first. Select the **whole microSD device**, carefully checking its capacity.
Write the image and wait for verification to finish. Copying the `.img.gz`
as a normal file onto a FAT partition does not install the system.

Windows may show multiple volumes afterwards and offer to format the Linux
partition. **Cancel that format prompt.** Safely eject the entire card, then
insert it in the S9. Do not manually reformat either created partition.

## 2. Install the current boot image

In TWRP: **Install → Install Image → select the Public Preview 1 `.img` → Boot**.
Reboot with the prepared card inserted. This flow does not require formatting
Android `/data`. Keep the old boot image available for restoring Android.

The boot expects the prepared `DENIAL_S9` ext4 root and the port's marker;
a generic Arch card or blank card is not a substitute for the original base.

## 3. Complete the initial system setup

Follow the base image's Denial setup screens and set the account/password
for this installation. Do not reuse the tester's password. This boot update
does not create a universal account, change passwords or carry personal data.

Connect Wi-Fi, then open **S9 Tools**. If its GUI dependencies are missing,
the launcher opens the visible setup helper. Use your account's sudo password
when requested. Once the GUI is available, administrator actions use the
native password dialog; **Touch keyboard** is its local fallback.

Use **Install network support** if the WWAN plugin or provider database is
missing. This requires internet access and briefly restarts NetworkManager.
Then select **Connect mobile data**. Use **Edit carrier and APN** if the carrier
or MVNO requires a manual profile or SIM PIN handling.

USB tethering is initially off. Use **Turn USB tethering on** only when needed.
Apps installed by the tester, personal settings and the tester's Droidloom
Android data are not included. Droidloom's own initial setup may still be
required on a fresh installation.

## Publication gate

The boot update has offline packaging/authentication checks. A clean install
of this exact base + boot combination still needs testing on a spare card
before advertising this as a validated first-install package. Keep the
currently working card intact while doing that validation.

The publisher should provide the base image's original filename, full SHA256,
the matching boot checksum, source/build archive and known limitations. These
instructions do not claim the locally held gzip file has been inspected here.
