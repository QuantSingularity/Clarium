-- Made up names for trying out PEP screening. Never load them into a real
-- system: real customers with these names would be flagged.
INSERT INTO pep_list (full_name, aliases, country, position, risk_level, source) VALUES
  ('John Doe',    '["J. Doe", "Johnny Doe"]',         'US', 'Former Minister of Finance',     'high',   'sample data'),
  ('Jane Smith',  '["J. Smith"]',                     'UK', 'Current Deputy Governor',        'medium', 'sample data'),
  ('Carlos Ruiz', '["C. Ruiz", "Carlos R."]',         'MX', 'Former State Governor',          'high',   'sample data'),
  ('Li Wei',      '["Wei Li", "L. Wei"]',             'CN', 'Senior Party Official',          'high',   'sample data'),
  ('Ahmed Hassan','["A. Hassan", "Ahmed H."]',        'EG', 'Former Central Bank Director',   'medium', 'sample data')
ON CONFLICT DO NOTHING;
