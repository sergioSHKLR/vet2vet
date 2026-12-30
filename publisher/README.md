# Vet 2 Vet keepsake publisher

Keepsake codes open at `https://vet2vet.shklr.org/CODE`. Codes are case-insensitive.
The PDF files and code pages are stored in this Vet 2 Vet repository.
Kyle's code remains `PHR2`: https://vet2vet.shklr.org/PHR2.

Settings are in `publisher-settings.json`: short address, PDF address, local PDF
repository and folder, Git remotes, and lookup page. If hosting changes later,
existing codes already printed must be migrated separately.

## Setup

Install poppler-utils, zbar-tools, and Python's pypdf:

```sh
sudo apt install poppler-utils zbar-tools
python3 -m pip install -r publisher/requirements.txt
```

Use a clean, dedicated clone. If working from a linked worktree, remove requires
a standalone clone. Start from an up-to-date copy. Git uses your existing
credentials; the tool stores no keys.

## Commands

Run from the repository directory:

```sh
python3 keepsake.py reserve "Person Name" --slug person-name
python3 keepsake.py reserve "Person Name" --slug person-name --push

python3 keepsake.py publish CODE export.pdf
python3 keepsake.py publish CODE export.pdf --output /tmp/keepsake-preview.pdf
python3 keepsake.py publish CODE export.pdf --commit
python3 keepsake.py publish CODE export.pdf --push

python3 keepsake.py lookup CODE

python3 keepsake.py remove CODE
python3 keepsake.py remove CODE --commit
python3 keepsake.py remove CODE --push
```

- **Reserve** creates a local commit and prints the address to paste into the
  builder. Its page says the keepsake is not published yet. Only `--push` puts
  that reserved page online. To publish just the reservation after saving it,
  the local commit will also be included when that keepsake is published.
- **Publish** checks the QR code on rendered page 1, rejects other external
  links, and adds screen-only, non-printing Back links. It is a dry run by
  default. Publishing the same code again replaces the PDF at the same address.
- **Remove** is also a dry run by default. A real removal lists the histories it
  will overwrite and requires typing `REMOVE CODE`. It removes the PDF and
  label from local history and permanently retires the code. Old clones must
  be discarded afterward.
- Only an explicit `--push` sends changes to the remote `main` branch and
  checks the live site.

Delete any saved preview PDFs after removal if they contain that keepsake.

Pending, removed, and unknown-code pages do not display a name. The root page
and its lookup form do not list codes or names.

## What remains after a force-push

GitHub may retain old commits in forks, cached views available by commit SHA,
and pull request references. Request removal of GitHub's remaining copies from
GitHub Support; Support considers eligible sensitive-data requests. Fork owners
must clean or delete their own forks. See
[GitHub's guide](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/removing-sensitive-data-from-a-repository).
