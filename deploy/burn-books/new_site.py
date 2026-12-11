"""Create a Burn Books tenant site with its secrets read from the environment, never from argv.

`bench new-site --db-root-password=... --admin-password=...` puts both passwords in the process
list. This calls the same installer function in-process instead. Run inside the backend container
from the bench's sites directory:
  SITE=acme-books.axiom-x.us DB_ROOT=... ADMIN_PW=... ../env/bin/python new_site.py
(provision_tenant.sh passes DB_ROOT and ADMIN_PW to docker by name, so they stay off argv there too.)
"""

import os
import shutil
import sys

import frappe
from frappe.installer import _new_site

site = os.environ["SITE"]
if os.path.isdir(site):
	print("RESULT site exists:", site)
	sys.exit(0)
frappe.init(site, new_site=True)
try:
	_new_site(
		None,
		site,
		db_root_username="root",
		db_root_password=os.environ["DB_ROOT"],
		admin_password=os.environ["ADMIN_PW"],
		install_apps=["frappe_books"],
		mariadb_user_host_login_scope="%",
	)
except BaseException:
	# A failed install leaves a half-made site folder that a rerun would take as done; remove it
	# so rerunning the same command starts clean.
	frappe.destroy()
	shutil.rmtree(site, ignore_errors=True)
	print("RESULT site creation failed; partial site removed:", site)
	raise
print("RESULT site created:", site)
