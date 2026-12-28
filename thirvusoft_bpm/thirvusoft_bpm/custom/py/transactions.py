"""Short transactions of their own, for work in the background and for many documents one after the other."""

import random
import time
from contextlib import contextmanager

import frappe

# Other work changed or held the same rows at that moment. Nothing is wrong with the document itself.
CONFLICTS = (frappe.QueryDeadlockError, frappe.QueryTimeoutError)


@contextmanager
def own_transaction():
	"""What happens inside is committed as a whole or not at all, and reads the database as it is now (the
	commit on entry ends the older read snapshot). The one place that knows that tests must neither commit
	nor roll everything back: they get a savepoint."""
	if frappe.flags.in_test:
		frappe.db.savepoint("own_transaction")
	else:
		frappe.db.commit()
	try:
		yield
	except Exception:
		frappe.db.rollback(save_point="own_transaction" if frappe.flags.in_test else None)
		raise
	if not frappe.flags.in_test:
		frappe.db.commit()


def try_again(work, times=5):
	"""The result of `work`, which needs a transaction of its own: it is started again after a conflict."""
	for attempt in range(1, times + 1):
		try:
			return work()
		except CONFLICTS:
			if attempt == times:
				raise
			time.sleep(random.uniform(0.1, 0.5))
