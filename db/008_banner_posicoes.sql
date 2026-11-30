-- A tabela banner nasceu com um check que só aceitava 4 posições
-- (topo, listas, lateral, rodape). O painel oferece 7, com as três da home.
-- Gravar banner em Home 1, 2 ou 3 estourava o check e derrubava a requisição
-- com 500 — a tela dizia "erro interno" e nada era gravado.
alter table banner drop constraint if exists banner_posicao_check;

alter table banner
  add constraint banner_posicao_check
  check (posicao in ('home1','home2','home3','topo','listas','lateral','rodape'));
