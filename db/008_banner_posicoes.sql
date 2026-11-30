-- A tabela banner nasceu com um check que só aceitava 4 posições
-- (topo, listas, lateral, rodape). O painel oferece 7, com as três da home.
-- Gravar banner em Home 1, 2 ou 3 estourava o check e derrubava a requisição
-- com 500 — a tela dizia "erro interno" e nada era gravado.
--
-- Roda inteira num bloco: se o check antigo tiver outro nome, procura e
-- troca; nunca deixa a tabela sem regra de posição.
do $$
declare
  c record;
begin
  for c in
    select conname from pg_constraint
     where conrelid = 'banner'::regclass
       and contype = 'c'
       and pg_get_constraintdef(oid) ilike '%posicao%'
  loop
    execute format('alter table banner drop constraint %I', c.conname);
  end loop;

  alter table banner
    add constraint banner_posicao_check
    check (posicao in ('home1','home2','home3','topo','listas','lateral','rodape'));
exception
  when duplicate_object then null;
end $$;
