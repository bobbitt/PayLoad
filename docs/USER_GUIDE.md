# PayLoad user guide

## Signing in
Use your username and password. "Forgot your password?" emails a one-time link (valid 1 hour). Five failed attempts for an account
(or twenty from one address) within 15 minutes lock sign-in temporarily. Sessions end after 8 idle hours or on **Logout**.

## Roles
| | Administrator | Normal User | Auditor |
|---|---|---|---|
| Record/edit own time (start, pause, resume, stop, past entries) | ✔ | ✔ | ✖ |
| Edit any user's entries, correct historical rates | ✔ | ✖ | ✖ |
| Reports and CSV export | all users | own entries | all users (read-only) |
| Admin screen (clients, projects, tasks, users) | ✔ | ✖ | ✖ |
| Audit log | ✖ | ✖ | ✔ (read-only) |

All rules are enforced on the server; hiding a button is never the only protection.

## Main 🏠
* **Log New Time Entry** starts a timer using your last client/project/task (first time: you choose them). Only one timer can run per user.
* While running: **Pause ⏸️** (billable time and value freeze), **Resume ▶️**, **Stop ⏹️** (confirm or adjust the end time), **Edit ✏️**
  (start, client, project, task, notes, pauses). Changing the task adopts the new task's current rate.
* The clock is for display; figures come from the server and re-sync automatically, so refreshes, sleeping phones and server restarts don't lose time.
* **Recent time entries**: five most recent (use *Show more*). Unsubmitted entries are highlighted; mark them submitted from the list or the edit page.
* **Add a past entry** records forgotten time, including pauses.

## Reports 📊
Filter by date range (your timezone), clients, projects, tasks, submitted status. Time overlapping the range is counted proportionally (including pauses).
*Expand* shows every entry with its pauses; *Export* downloads the CSV for what you see (filters and generation time are written at the top).
Values always use each entry's own historical rate.

## Admin 🔑
Add/rename/deactivate/reactivate clients, projects and tasks (tasks also have an hourly rate in CAD, zero allowed). Changing a rate affects
only new or re-tasked entries. Users: create (they receive an email to set their password), edit username/email/role/timezone,
deactivate/reactivate, or **Force reset** (signs them out and emails a reset link). The last active Administrator cannot be removed.
Nothing referenced by time entries is ever deleted.
