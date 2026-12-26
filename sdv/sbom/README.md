# The list of third-party software (sdv/sbom)

[sbom.cdx.json](sbom.cdx.json) lists what the platform is built from: name, version, source, pin and licence, as
CycloneDX 1.6. [sbom.py](sbom.py) writes it from the pin files of the tree.

```
python3 sdv/sbom/sbom.py write     write the list again
python3 sdv/sbom/sbom.py check     exit 1 when the list is stale or lacks a pin
python3 sdv/sbom/sbom.py loose     print the references whose content can change
```

`check` reads every tracked file for the shapes a pin has, without knowing the file. It fails when it finds a value the
list does not carry, and when a lock-like file has no reader. The test runs it, so a new pin needs a reader in `sbom.py`
or a row in [known.json](known.json). Only tracked files are read: `git add` a new file first.

A pin does not say what is inside it. The tables in [captures/](captures/) do: the packages of an image, the crates or
Bazel modules of a lock file. Each names the pin it was read for. When that pin moves, `check` fails until the table is
made again with [lookup.py](lookup.py):

```
python3 sdv/sbom/lookup.py table FROM NAME USE OF     a table from a scanner's file, a Cargo.lock or an image's root
python3 sdv/sbom/lookup.py licences                   the licences of new Python, Maven and Cargo packages
python3 sdv/sbom/lookup.py osv OUT.json               the known vulnerabilities of the listed versions, from OSV
```

`lookup.py` needs the network and is run by hand. It sends public package names with versions, and public commits.

## What it does not show

- The Python packages that kuksa's CAN and CSV provider images hold inside one frozen program. Their tables show the base
  image only.
- What LiteRT-LM's native library bundles. Its archive names those projects in THIRD_PARTY_NOTICE.txt; the list has the
  library as one row.
- The project's own images and binaries. They are pinned in `sdv/stack/images.json`; the list has what they are built from.
  A rebuild moves their pins and needs no change here.
- The packages of the CARLA server and of the mock provider, both used on the PC alone.
- What Autoware's own build put under `/opt/autoware`, and the packages the hosts have installed; the
  hosts' main software (the QNX SDP, JetPack, Docker) has one row each.
- The Autoware tables are of one architecture each. The guest image's table is a copy of the image's lock file;
  nothing here notices when that file moves.
- A licence is what the package's own metadata names. It is not legal advice, and one name can stand for many files.
- A listed vulnerability is a candidate. Whether the affected code runs here is read by a person.
