-- Where the old value came from ("tag", "manual"), so undoing an edit restores that as well. An empty
-- string means no source was recorded; NULL marks an edit made before this column existed.
ALTER TABLE edit_history ADD COLUMN old_provenance TEXT;
