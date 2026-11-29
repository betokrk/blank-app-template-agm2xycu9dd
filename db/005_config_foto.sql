-- Foto do cabeçalho da home, editável no painel. Migração aditiva.
alter table config_portal add column if not exists foto_hero text;
