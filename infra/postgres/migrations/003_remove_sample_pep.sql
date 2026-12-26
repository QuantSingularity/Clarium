-- Remove the made up PEP entries that earlier schemas loaded into every
-- database. Only exact matches of the seeded rows are deleted. Safe to re-run.
DELETE FROM pep_list
WHERE (full_name, position, source) IN (
    ('John Doe',     'Former Minister of Finance',   'sample data'),
    ('Jane Smith',   'Current Deputy Governor',      'sample data'),
    ('Carlos Ruiz',  'Former State Governor',        'sample data'),
    ('Li Wei',       'Senior Party Official',        'sample data'),
    ('Ahmed Hassan', 'Former Central Bank Director', 'sample data'),
    ('John Doe',     'Former Minister of Finance',   'UN Sanctions List'),
    ('Jane Smith',   'Current Deputy Governor',      'HM Treasury'),
    ('Carlos Ruiz',  'Former State Governor',        'OFAC SDN List'),
    ('Li Wei',       'Senior Party Official',        'EU Sanctions'),
    ('Ahmed Hassan', 'Former Central Bank Director', 'FATF List')
);
