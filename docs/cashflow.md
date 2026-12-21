# Cash flow

```bash
uv run stonksmith monarch -M cashflow     # read it from Monarch
uv run stonksmithdb cashflow              # show it, offline
```

Everything else StonkSmith records is what you hold. This is what moves: each
month's income and spending as Monarch categorises it, where the spending went,
what was left over, and Monarch's own net-worth readings, which count the
mortgage, the cards and the checking account the investment view leaves out.

It reads through the same Monarch sign-in the account sync uses, under the same
`mcp:read` grant. If `stonksmith monarch -M monarch` already works, this needs
no setup. See [Monarch](brokers.md#monarch) for the sign-in.

![stonksmithdb cashflow, run against the demo's invented household](images/cashflow-demo.png)

*`stonksmithdb cashflow` from `stonksmith-demo`. Every figure is invented.*

## What it reads

Three read-only tools, once each per run:

- `GetCashFlow`, grouped by month and filtered to income.
- `GetCashFlow`, grouped by month and category group and filtered to expenses.
- `GetNetWorthHistory`, one reading a month.

Pending transactions are left out, because their amounts still change. Monarch's
transfers are neither income nor spending, so moving money into a brokerage
account counts as saving, not as spending. If you budget those deposits under an
expense category group instead, see
[Saving that Monarch files as spending](#saving-that-monarch-files-as-spending).

By default it reads 13 calendar months, the current one included. Give
`-o MONTHS=24` to read more, up to 120. A later run replaces the months it reads
again and keeps the older ones, so a nightly run of the default builds a history
longer than 13 months.

The run log names how many months and readings it stored and never a dollar
figure, because a scheduled run's log is kept on disk. The figures are for
`stonksmithdb cashflow` to show when you ask.

## Where it is kept

In `monarch.db` in the workspace, in three tables of its own:
`cash_flow_months`, `cash_flow_groups` and `net_worth_readings`. That file is
already readable by you alone and already in every [backup](backups.md), and the
account views read only their own tables. Nothing goes in the config file.

## Saving that Monarch files as spending

Monarch counts a transfer between your own accounts as neither income nor
spending. But if you budget your brokerage, IRA or savings deposits as their own
expense category group, as a conscious-spending or pay-yourself-first plan does,
Monarch counts every one of those dollars as spent. The savings rate is then too
low by exactly what you saved, and `monthly_contribution = measured` projects
too little.

Name those groups in the config, one per line, spelled as Monarch shows them:

```ini
[MONARCH]
savings_groups =
    Brokerage Deposits
    Emergency Fund
```

A named group leaves the spending column and joins the saving. Income does not
change, so the saved figure and the rate rise by exactly what the group took:

- `stonksmithdb cashflow` adds a **To savings** column, names the groups it
  counted as saving, and adds what they took to the summary line. They are left
  out of **Where it went**, since that money was not spent.
- `stonksmithdb retirement` measures the saving with them included, and says how
  much of the monthly figure came from them.

It takes effect the next time you run either command, with no new read from
Monarch: what is stored is Monarch's figures as read, and the setting is applied
when they are shown. Take a name out and the view goes back to Monarch's.

Case and spacing are not compared, so `brokerage deposits` matches. A name that
no stored month has is not an error, because a group can be empty for a year,
but the view says so in a `[!]` line, so a typo does not quietly leave the rate
where it was.

It works on whole category groups, because that is how the spending is read and
stored. A deposit filed under a category in a group of everyday spending, such
as one category inside **Financial**, stays spending. Give it a group of its own
in Monarch, or file it as a transfer.

## What `stonksmithdb cashflow` prints

From an invented household:

```
[+] Cash flow from Monarch, read 2026-12-20

    Month          Income     Spending        Saved  Rate     Net worth
    2026-10        $6,000       $5,000       $1,000   17%      $101,000
    2026-11        $6,000       $4,500       $1,500   25%      $103,000
    2026-12*       $3,000         $900       $2,100   70%             -

[*] * The month is not over; it is left out of every average.
[+] 2 full month(s), 2026-10 to 2026-11: income $12,000, spending $9,500, saved $2,500 (21% of income), $1,250 a month
[+] Where it went: Fixed Costs 63%, Guilt-Free 26%, Auto & Transport 11%
[+] Net worth: $101,000 on 2026-10-01 to $103,000 on 2026-11-30, $2,000 (Monarch's figure, debts included)
```

- **The rate is saved over income**, and a dash when a month had no income.
- **The month in progress is shown and starred**, and left out of the average,
  the shares and the retirement figures. By the 20th it holds most of a
  paycheck and two-thirds of the spending, which reads as a savings rate nobody
  has.
- **The averages cover the newest 12 full months** that were read, or fewer when
  fewer have been read, and the line says how many.
- **Where it went** is Monarch's category groups over the same months, largest
  first, five at most. A group that came out positive, such as a month of
  refunds, is not ranked as spending.
- **The net-worth column** is the latest reading Monarch gave in that month.
  Monarch dates its monthly readings on the first, so the column for a month
  usually holds the reading taken as that month began.

A month Monarch reported spending for and no income has an income of 0, since
Monarch was asked and had none. A month neither read mentions is left out of
the table rather than shown as a month of zeros.

The command reaches no network, needs no login and writes nothing. It opens
`monarch.db` read-only, so it cannot create the file. It is one of the
`READ_ONLY_COMMANDS`. It exits non-zero when nothing has been read yet.

## In the morning brief

Once a cash flow is stored, `stonksmithdb brief` carries a **Saving** card: the
newest full month's saving and rate, the trailing savings rate, and Monarch's
net worth with its month-end trend. It reads the same stored rows, with the
same `savings_groups`, so it shows the same figures as this view. See
[*What you saved, from Monarch*](brief.md#what-you-saved-from-monarch).

## With the retirement projection

Once a full month is stored, `stonksmithdb retirement` prints a line from it,
before the pension: spending over the last year and the average monthly saving.
When `target_income` is set it also restates the target in today's dollars at
`inflation_percent`, because the target is in retirement-date dollars and is
only comparable with today's spending once it is brought back.

That line changes no number. To project with the saving Monarch measures
rather than a typed figure, set:

```ini
[RETIREMENT]
monthly_contribution = measured
```

The projection then adds the average monthly saving over the newest 12 full
months, posting each month as a typed `monthly_contribution` would. It needs at
least six full months. With fewer, or none read, the command fails and says to
run the cash-flow module, because one month with a bonus or a car repair in it
would otherwise set thirty years of deposits. Spending above income adds
nothing, and the command says so.

Use it only when what you save leaves your checking account. TSP contributions
come out of pay before Monarch sees it, so they are not in the measured figure
and are not counted twice. Money that stays in checking is counted as saving
even though it is not invested. Deposits budgeted under an expense category
group count only once that group is in
[`savings_groups`](#saving-that-monarch-files-as-spending). See [Retirement](retirement.md#the-portfolio).

## What it is not

- **A budget.** It reports what happened. It sets no targets and sends no
  alerts.
- **Your categories, corrected.** A transfer Monarch filed as spending, or a
  reimbursement filed as income, moves the rate. Fix the category in Monarch
  and the next run picks it up. A whole group of deposits can be counted as
  saving with [`savings_groups`](#saving-that-monarch-files-as-spending), but a
  single transaction cannot.
- **Written back to Monarch.** Nothing here can change a transaction, a
  category or a balance. The grant is `mcp:read`, and a token granted more is
  refused at sign-in (TM-17 in the [threat model](threat-model.md)).
