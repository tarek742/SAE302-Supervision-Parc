-- A executer une seule fois sur une base deja chargee pour harmoniser
-- la propriete des objets vers sae_app (schema.sql le fait d'office
-- pour les nouvelles installations).
-- Lancer en tant que postgres :
--   psql -U postgres -d sae_supervision -f db/fix_owners.sql

ALTER TYPE  user_role    OWNER TO sae_app;
ALTER TABLE users        OWNER TO sae_app;
ALTER TABLE agents       OWNER TO sae_app;
ALTER TABLE measures     OWNER TO sae_app;
ALTER TABLE thresholds   OWNER TO sae_app;

ALTER SEQUENCE users_id_seq     OWNER TO sae_app;
ALTER SEQUENCE agents_id_seq    OWNER TO sae_app;
ALTER SEQUENCE measures_id_seq  OWNER TO sae_app;
