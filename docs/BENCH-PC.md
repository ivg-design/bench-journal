# Bench PC link for OpenScope

Use this option when the 2C23T plugs into a Linux bench PC and Bench Journal runs on a Mac.
The bench PC keeps both USB interfaces. The Mac opens an SSH session for serial data and makes
short read-only requests for screenshots. The helper runs on demand under the SSH user.
No extra listener, background service, firmware update or password in Bench Journal is needed.

The firmware saves the LCD to its FAT volume. Its storage interface then signals that the medium
is absent twice and has changed once. A USB forwarding layer can reset the shared device during
a host remount, interrupting serial data too. This mode leaves the volume unmounted and lets
Linux process those notifications. See the [firmware storage implementation](https://github.com/rosenrot00/OpenScope-2C23T/blob/c50965ea6af3f08c8894e7579019f2cb20b060b0/src/usb_msc.c#L1269-L1273).

## Set up the Linux host

The included helper targets one OpenScope runtime USB device, VID 2E3C, PID 5720, with the
8 MiB W25Q RAW FLASH disk. Use an account that can open the scope serial port and belongs to
the dialout group. The included udev rule gives that group read access to the matching block
device and tells UDisks to leave it unmounted. Review the rule before installing on shared hosts.

1. Stop outputs and finish any file operations. Release the scope in Bench Journal. If another
   computer owns it through USB forwarding, unmount the scope storage there before returning USB
   ownership to Linux. Keep automatic USB forwarding off for this device.
2. Copy the two files from [scripts/bench](../scripts/bench/) to the Linux account. In the
   directory containing them on Ubuntu, run the following commands.

```sh
sudo apt-get install --no-install-recommends python3-serial mtools
install -d -m 700 ~/.local/lib/bench-journal
install -m 600 scope_link.py ~/.local/lib/bench-journal/scope_link.py
sudo install -m 644 99-bench-journal-scope.rules /etc/udev/rules.d/
sudo udevadm control --reload-rules
```

3. Attach the instrument after the rule is loaded. If already attached, finish any active
   transfer and unmount only its volume before reconnecting the device. Check that Linux sees
   the unmounted disk and the helper can list the existing images.

```sh
lsblk -o NAME,MODEL,SIZE,MOUNTPOINTS
python3 -I ~/.local/lib/bench-journal/scope_link.py list
```

A valid response starts with `BJ-SCOPE 1` and the USB instance. An empty image list is valid.
The helper refuses ambiguous devices, a mounted disk, an unexpected model or size, and a USB
instance change. It has no file-write command. The scope firmware performs the save.

When upgrading from 0.7.0, replace the Linux `scope_link.py` with the updated copy using
the same install command. Reconnect in Bench Journal. The udev rule is unchanged.
Old and new clients can connect to either helper. For the connection timeout protection,
use 0.8.1 or newer on both ends and check that `link.o2.leased` is true in `/api/state`.

## Configure the Mac

Use a verified SSH alias with a known host key and working noninteractive authentication.
Create `~/.config/bench-journal/scope-ssh.json` with your own alias and absolute SSH configuration
path. Both files must belong to your user and be writable only by that user.

```json
{"host":"YOUR_ALIAS","config":"/absolute/path/to/ssh/config"}
```

Use the disconnected 2C23T badge to choose **Bench PC**, then **Connect**. The connected badge
shows **Bench PC · SSH**. Enable control and choose **Save LCD**. Allow about ten seconds for the
firmware write, media polling and import. A short pause in telemetry during the firmware write
can occur. The app checks the USB instance and accepts one new 320 × 240 RGB565 bitmap.
It never remounts the disk or resends the screenshot command on failure.

The backend choice persists. Auto-connect is optional. **Release** closes the SSH stream and
suppresses auto-connect until you reconnect or restart the server. A lost connection clears
control and leaves previous readings available for review. Check the actual instrument output
before resuming control. The link sends no output commands on reconnect.

The helper splits SSH input into complete commands and spaces the USB writes at least
30 ms apart. An incomplete command is discarded when the stream ends. Every ten seconds
the Mac renews the connection using a blank line that the helper consumes locally. If the
Mac disappears, the new helper releases the port after 45 seconds without client input,
even if the scope is still streaming. A blocked SSH output pipe also has a write timeout.
After eight seconds without device messages the app checks the link with a read-only
`VER?` when the command queue is idle. Two unanswered probes with no intervening data
take the link offline. Auto-connect can then reconnect in read-only mode.

## Troubleshooting and removal

- If the handshake fails, check the SSH alias, verified host key, dialout membership and that
  no other application or USB forwarding client holds the scope. Run the helper's list command.
- If storage verification fails, check the unmounted disk, udev rule and read permissions.
  If the firmware confirmed a save and import failed, check the image list before another shot.
- To return to USB, release the scope, select **Local USB**, then connect it to the Mac.
  To remove the optional setup, delete the profile, helper and the specific udev rule above,
  reload the rules and reconnect the instrument when idle.
