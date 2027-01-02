# NCES school catalog

Momentum's `NCESSchool` model is a shared reference catalog for public and
private schools. It is not owned by an organization. Student records and
application drafts may link to a catalog entry, indicate that the student is
homeschooled, or retain an unlisted school name. Homeschooling needs no school
name; unlisted schools do. Existing names containing "homeschool" are not
reclassified. Student information remains subject to existing organization and
role access rules.

The transition is not complete: the organization-owned `School` and
`SchoolDistrict` models and legacy student school links still exist. Importing
the catalog does not match or migrate those records. Existing assignments need
separate review and matching.

## Reconcile legacy schools

Lead Mentors can open **Schools → Reconcile NCES schools** in their
organization. Each legacy school appears once with counts of linked students,
eligible students, and matching active typed application drafts. Select a school
to see spelling-tolerant suggestions within its state (or city when state is
missing), or search the shared catalog manually. Compare the displayed address,
location, identifier, type, and source year; suggestions are never assignments.

Choose a catalog entry and optionally select individual matching drafts, then
review the named students and draft applications in the preview and explicitly
confirm. Only students in the current organization with the legacy school and
neither an NCES selection, homeschool indicator, nor a separate unlisted-school
name are updated. Homeschooled drafts are also excluded. Existing NCES,
homeschool and unlisted-school selections, legacy school and district
records, and other organizations are retained. The draft choices are restricted
to active, non-superseded typed-profile drafts whose unselected school name
exactly matches the legacy name; legacy JSON-only applications are not changed.
An applicant can subsequently change their answer. The operation records an
organization-scoped audit event and fails if the audit cannot be saved.

Previews expire after 15 minutes and are tied to the user and organization.
Changes to the selected school, catalog entry, linked student set or revisions,
or selected drafts invalidate the preview; start again if it is stale. No
mapping is stored for future records. Reconciliation does not import catalog
data, alter unrelated drafts, or delete legacy records.

## Data sources and links

Fill in the sources used to obtain future updates:

- Public school locations download: https://catalog.data.gov/organization/ed?sort=relevance&q=Public%20School%20Locations%20-%20Current
- Private school locations download: https://catalog.data.gov/organization/ed?q=Private%20School%20Locations%20-%20Current&sort=title
- Public school field definitions or data documentation: https://nces.ed.gov/opengis/rest/services/K12_School_Locations/EDGE_GEOCODE_PUBLICSCH_2425/MapServer/0
- Private school field definitions or data documentation: https://nces.ed.gov/opengis/rest/services/K12_School_Locations/EDGE_GEOCODE_PRIVATESCH_2324/MapServer/0

The reference files used for this implementation were
`school_locations_2025-2026_public.csv` and
`school_locations_2025-2026_private.csv`. The filename alone does not establish
the school year of every record; the importer stores each row's `SCHOOLYEAR`.

## Reconciliation display and address discrepancies

The reconciliation list hides legacy schools with no students or matching
active drafts by default. Use **Show unused schools** to include them.
Schools used only by matching drafts remain visible for separate review.

Review and confirmation show both the legacy and NCES addresses. Match the
school's identity and region; a catalog address may describe an earlier location.
Verify discrepancies independently rather than relying on a similar name alone.
The shared catalog retains the source address and is not edited through
reconciliation. A future import may correct it; local address overrides would
require a separate design so they are not overwritten by imports or applied to
other organizations.

## Catalog fields

Identifiers and geographic codes are stored as text to preserve leading zeroes.
Private-school PPINs may contain letters as well as digits (for example,
`A0100026`); they are preserved as supplied, not converted to numbers.

| Source fields | Model fields | Meaning |
| --- | --- | --- |
| `NCESSCH`, `PPIN` | `ncessch`, `ppin` | Public and private school identifiers, respectively. |
| `LEAID` | `lea_id` | Public school district identifier, not a district name. |
| `OPSTFIPS` | `op_state_fips` | Public school's operating state FIPS code. |
| `NAME`, `STREET`, `CITY`, `STATE`, `ZIP` | `name`, `street`, `city`, `state`, `zip_code` | School name and reported location. |
| `STFIP`, `CNTY`, `NMCNTY`, `LOCALE` | `state_fips`, `county_fips`, `county_name`, `locale_code` | Location state and county FIPS codes, county name, and locale code. |
| `CBSA`, `NMCBSA`, `CBSATYPE` | `cbsa_code`, `cbsa_name`, `cbsa_type` | Core based statistical area code, name, and type. |
| `CSA`, `NMCSA` | `csa_code`, `csa_name` | Combined statistical area code and name. |
| `CD`, `SLDL`, `SLDU` | `congressional_district`, `state_legislative_district_lower`, `state_legislative_district_upper` | Congressional and state legislative districts, as reported by the source. |
| `LAT`, `LON`, `SCHOOLYEAR` | `latitude`, `longitude`, `source_school_year` | Coordinates and source school year. |

`school_type` records whether a row is public or private. The primary key
`catalog_id` is the public `NCESSCH`, or `PPIN` followed by the private `PPIN`
(for example, `PPIN00000033`). The prefix keeps the two identifier namespaces
separate. `OBJECTID` and `Shape` are not imported.

## Importing and updating

Imports are operator-run and separate from migrations. Prepare and verify the
files and schema in a local or test environment first. Follow the backup,
environment, and preview guidance in [operations.md](operations.md) before
writing to a shared or production database.

1. Download public and private school-location CSVs separately. Check their
   school years, headers, field formats, and source documentation against the
   importer before using a new release. Keep identifier columns as text.
2. Preview each file against the intended database. `--file` is required;
   without `--commit` the command writes nothing:

   ```text
   python manage.py import_nces_schools --file school_locations_2025-2026_public.csv
   python manage.py import_nces_schools --file school_locations_2025-2026_private.csv
   ```

3. Review the created, updated, unchanged, invalid, and duplicate counts and
   examples. The command reports progress every 400 rows. `--limit 50` can
   preview a small sample; omit it for the complete file. If rows lack
   `SCHOOLYEAR`, `--source-year 2025-2026` supplies a fallback without replacing
   a year already present in a row.
4. Once the full preview and target environment are verified, repeat each
   command with `--commit` to write its changes. Public and private files must
   be run separately.

The importer recognizes public files by `NCESSCH`, `LEAID`, and `NAME` headers
and private files by `PPIN` and `NAME`; mixed identifier headers are rejected.
It updates matching catalog IDs and creates new ones, so repeating the same
file is idempotent. Invalid rows and later duplicate IDs in a file are skipped
and reported. A committed file is processed in a database transaction.

An update **does not delete or deactivate** catalog entries absent from the
new file, so an entry's presence does not prove a school is currently open.
Matching rows are updated from the supplied data; missing optional columns or
empty values can replace previously stored values with blanks. Review changed
source formats before importing. The command does not create legacy
organization-owned schools or automatically update student assignments.

After the public/private schema migration, existing public catalog rows retain
their original primary keys and links, but their new `ncessch` and geographic
fields are blank until a public-file import populates them.
