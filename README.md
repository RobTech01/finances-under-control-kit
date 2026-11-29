# Finances Under Control Kit

See your savings rate, your fixed costs and where your money moved, from
your own bank exports. It runs on your machine. Nothing is uploaded.

## What it does

You export your transactions from each bank. The tool reads the files,
nets the transfers between your own accounts, finds your recurring
payments, and prints one page:

1. **Logs**: what the page saw and what it did not see.
2. **The five numbers**: savings rate, fixed-cost ratio, recurring
   margin, income streams, emergency fund.
3. **Moved between your accounts**: transfers, kept out of the numbers.
4. **Fixed costs**: recurring payments, ranked by cost per year.
5. **Largest variable payees**: where the rest went.

## Supported exports

| Format | State |
|---|---|
| camt.052 / camt.053 XML (ISO 20022), offered by many European banks | The camt.052.001.08 layout is checked on a real file. Other layouts are not yet. |
| Trade Republic CSV | Checked on a real file. |
| PayPal activity CSV (English column names) | Checked on a real file. |
| Revolut CSV | Not yet checked on a real file. |
| DKB CSV (2023 layout) | Not yet checked on a real file. |
| N26 CSV | Not yet checked on a real file. |

The page marks every file whose format is not yet checked.

## Run it

You need Python 3.10 or newer. There is nothing to install: the tool
uses only the standard library.

```bash
git clone https://github.com/RobTech01/finances-under-control-kit.git
cd finances-under-control-kit
python3 -m fuck audit tests/fixtures/
```

That prints the page for the invented sample exports in this repo. For
your own files:

```bash
python3 -m fuck audit path/to/your/exports/
python3 -m fuck audit --html report.html path/to/your/exports/
```

Use the same date range for every source, at least 3 months. Unzip a
ZIP first. Keep your exports and reports out of git and out of synced
folders.

## Privacy

The tool makes no network calls and stores nothing. All sample data in
this repo is invented. Never put real bank data into an issue.

## On your phone

https://robtech01.github.io/finances-under-control-kit/ runs the same
audit in the browser. Pick your export files, and the page reads them
on the device. It sends nothing and stores nothing but its own files.
After the first load it works with no network. To keep it, add the page
to your home screen.

## Development

```bash
python3 -m pip install pytest
python3 -m pytest
```

## Licence

GPL-3.0, see [LICENSE](LICENSE). No warranty. This is no financial advice.
