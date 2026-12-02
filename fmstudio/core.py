"""Persistência de projeto FM. Não altera a imagem original e não implementa efeitos no PS1."""
from __future__ import annotations
import csv
import hashlib
import json
import os
import re
import shutil
import struct
import sys
from tempfile import NamedTemporaryFile
from datetime import datetime, timezone
from pathlib import Path

from .tables import (CARD_COUNT, EXE_DELTA, GUARDIAN_FIELDS, LEVEL_ADDR, STATS_ADDR,
                     SUPREME, decode_all, encode_ps1_star,
                     sha256, TYPE_NAMES, ATTR_NAMES, STAR_NAMES)
from .disc import DiscReader, DiscError
from .expanded import GOD_TYPE_ID
from .rarities import DEFAULT_RARITY, validate_rarity, name_style

SCHEMA_VERSION = 1
DEFAULT_NAME_COLOR = '#F1CF6E'  # Cor da prévia do Studio; não altera a ROM.
FIELDS = ('nome', 'descricao', 'cor_nome', 'raridade', 'ataque', 'defesa', 'tipo_id', 'atributo_id', 'nivel', 'guardian_1_id', 'guardian_2_id')
NUMERIC = ('ataque', 'defesa', 'tipo_id', 'atributo_id', 'nivel', 'guardian_1_id', 'guardian_2_id')
ENTRY_TYPE_EVENT = 'entrada_tipo'
ENTRY_GROW = 'marcador_por_entrada_tipo'
ENTRY_SHRINK = 'enfraquecer_tipo_entrada'
ENTRY_EFFECTS = {ENTRY_GROW: ENTRY_TYPE_EVENT, ENTRY_SHRINK: 'invocar'}
FILTER_COMBINATIONS = {'e': 'Tipo e atributo', 'ou': 'Tipo ou atributo'}
EVENTS = {
    'invocar': 'Ao entrar em campo', 'atacar': 'Ao atacar',
    'defender': 'Ao defender', 'destruir': 'Ao destruir outro monstro',
    'destruido': 'Ao ser destruído', 'inicio_turno': 'Início do turno',
    'fim_turno': 'Fim do turno', 'continuo': 'Enquanto no campo',
    'equipado': 'Enquanto equipado (encantamento)',
    'regra_deck': 'Regra de montagem de deck',
    ENTRY_TYPE_EVENT: 'Quando um monstro do filtro entra',
}
ACTIONS = {
    'aumentar_atk':'Aumentar ATK', 'reduzir_atk':'Reduzir ATK',
    'aumentar_def':'Aumentar DEF', 'reduzir_def':'Reduzir DEF',
    'dano_lp':'Causar dano aos LP', 'cura_lp':'♥ Recuperar LP ao entrar / evento',
    'vinculo_vida':'⚔♥ Vínculo com Vida (cura ao atacar ou ser atacado)',
    'aura_tipo':'Aura por tipo ou atributo',
    'bonus_por_tipo':'Recebe bônus por cartas no campo',
    'bonus_deck_tipo':'Recebe bônus por cartas no deck',
    'bonus_mao_tipo':'Recebe bônus por cartas na mão',
    'cura_lp_deck_tipo':'Recuperar LP por carta do tipo no deck',
    'dano_lp_deck_tipo':'Causar dano aos LP por carta do tipo no deck',
    'descartar_alvo':'Ao entrar: adversário descarta X cartas',
    'dano_monstro_alvo':'Causar dano ao monstro alvo',
    'limpar_armadilhas':'Ao entrar: destrói magias/armadilhas do oponente (como a 672)',
    'revelar_cartas':'Ao entrar: revela as cartas viradas do oponente (como a 350)',
    'espadas_reveladoras':'Ao entrar: Espadas da Luz Reveladora (348) por 1 a 3 turnos',
    'trocar_posicao':'Ao entrar: troca ataque ↔ defesa dos monstros do oponente',
    'mudar_terreno':'Ao entrar: muda o terreno (ou volta ao normal)',
    'equip_imune_armadilha':'Equipamento: imune a armadilhas',
    'equip_imune_magia_armadilha':'Equipamento: imune a mágicas e armadilhas',
    'equip_indestrutivel':'Equipamento: indestrutível',
    'equip_indestrutivel_batalha':'Equipamento: indestrutível por criaturas (em batalha)',
    'equip_atk':'Equipamento: aumenta ATK',
    'ataques_multiplos':'Ataca 2x ou 3x por turno',
    'monstro_indestrutivel':'Indestrutível',
    'monstro_indestrutivel_batalha':'Indestrutível por criaturas (em batalha)',
    'monstro_imune_magia':'Imune a mágicas',
    'monstro_imune_armadilha':'Imune a armadilhas',
    'dano_perfurante':'Dano perfurante',
    'nao_bloqueavel':'Não pode ser bloqueada (dano direto)',
    'perder_lp_por_ataque':'Controlador perde X LP a cada ataque',
    'sem_limite_deck':'Sem limite de cópias no deck',
    'limite_copias_deck':'Limite personalizado de cópias no deck',
    'bonus_por_carta_id':'Recebe ATK/DEF por carta específica',
    'bonus_cemiterio_tipo':'Recebe bônus por cartas no cemitério',
    'ataque_primeiro_turno':'Ataca no 1º turno',
    ENTRY_GROW: 'Acumular ATK/DEF por entrada',
    ENTRY_SHRINK: 'Ao entrar, reduzir ATK/DEF pelo filtro',
}
TARGETS = {
    'proprio':'Próprio / controlador',
    'inimigo':'Oponente / LP adversário',
    'aliados_tipo':'Monstros que atendem ao filtro',
    'monstro_alvo':'Monstro alvo',
    'monstro_equipado':'Monstro equipado',
}
SCOPES = {'aliados':'Apenas aliados', 'inimigos':'Apenas inimigos',
          'todos':'Ambos os lados'}
DECK_ACTIONS = {'bonus_deck_tipo','cura_lp_deck_tipo','dano_lp_deck_tipo'}
ONCE_ACTIONS = {'cura_lp_deck_tipo','dano_lp_deck_tipo','descartar_alvo','dano_monstro_alvo'}
ENTRY_SPELL_ACTIONS = {'limpar_armadilhas', 'revelar_cartas', 'espadas_reveladoras',
                       'trocar_posicao', 'mudar_terreno'}
TERRAINS = {0: 'Normal (sem terreno)', 1: 'Forest', 2: 'Wasteland', 3: 'Mountain',
            4: 'Sogen', 5: 'Umi', 6: 'Yami'}   # 1-6 = mágicas 330-335
MONSTER_PASSIVE_ACTIONS = {
    'ataques_multiplos','ataque_primeiro_turno','monstro_indestrutivel','monstro_imune_magia',
    'monstro_imune_armadilha','dano_perfurante','nao_bloqueavel','monstro_indestrutivel_batalha',
}

class ModError(ValueError):
    pass


def _timestamp():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def _read_csv(path: Path):
    with path.open('r', encoding='utf-8-sig', newline='') as f:
        return list(csv.DictReader(f, delimiter=';'))


def _write_csv(path: Path, rows: list[dict]):
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', encoding='utf-8-sig', newline='') as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]), delimiter=';', extrasaction='ignore')
        w.writeheader()
        w.writerows(rows)


def _write_json_atomic(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with NamedTemporaryFile(mode='w', dir=path.parent, prefix=f'.{path.name}.',
                                suffix='.tmp', encoding='utf-8', delete=False) as stream:
            tmp = Path(stream.name)
            json.dump(value, stream, indent=2, ensure_ascii=False)
            stream.write('\n')
        os.replace(tmp, path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def _bounded_int(value, name, low, high, step=1):
    try:
        v = int(str(value).strip())
    except (ValueError, TypeError) as exc:
        raise ModError(f'{name}: informe número inteiro') from exc
    if not (low <= v <= high) or v % step:
        raise ModError(f'{name}: esperado {low} a {high}' + (f' em múltiplos de {step}' if step != 1 else ''))
    return v


# The editor loads local project files and uses the same exact decimal
# representation for entry fields, CSV, JSON and combat logs.
if hasattr(sys, 'set_int_max_str_digits'):
    sys.set_int_max_str_digits(0)

PS1_CARD_STAT_MAX = 5110


def simulation_nonnegative_int(value, name: str) -> int:
    raw = str(value).strip()
    if not raw.isascii() or not raw.isdecimal():
        raise ModError(f'{name}: informe um inteiro não negativo.')
    return int(raw)


def positive_int(value, name: str) -> int:
    result = simulation_nonnegative_int(value, name)
    if result == 0:
        raise ModError(f'{name}: informe um inteiro positivo.')
    return result


def ps1_stat_compatible(value) -> bool:
    return isinstance(value,int) and 0 <= value <= PS1_CARD_STAT_MAX and value % 10 == 0


def ps1_stat_export_errors(project) -> list[str]:
    errors = []
    for key, fields in sorted(getattr(project,'edits',{}).items(),key=lambda x:int(x[0])):
        cid=int(key)
        if cid>CARD_COUNT or not (set(fields)&set(NUMERIC)):
            continue
        current=project.get(cid)
        if current.get('virtual'):
            continue
        for stat in ('ataque','defesa'):
            value=int(current[stat])
            if not ps1_stat_compatible(value):
                errors.append(f'#{cid:03d} {stat.upper()}={value}: '
                              'o PS1 aceita apenas 0–5110 em múltiplos de 10')
    return errors


def ps1_supports_god24(project) -> bool:
    """Identifica o perfil que tem nome, ícone e roteamento God24."""
    from .ps1_god24_chest import SOURCE_SHA256
    metadata = getattr(project, 'metadata', {}) or {}
    return metadata.get('base_sha256', {}).get('slus') == SOURCE_SHA256


def ps1_god24_card_ids(project) -> list[int]:
    """IDs com God no catálogo nativo disponível para o perfil vinculado."""
    return sorted(cid for cid in getattr(project, 'cards', {})
                  if 1 <= cid <= (740 if ps1_supports_god24(project) else CARD_COUNT)
                  and (cid > CARD_COUNT or not project.get(cid).get('virtual'))
                  and int(project.get(cid)['tipo_id']) == GOD_TYPE_ID)


def legacy_god_description_icon_card(project) -> int | None:
    """Preserva o glifo avulso dos projetos anteriores."""
    metadata = getattr(project, 'metadata', {}) or {}
    cid = metadata.get('ps1_god_icon_test_card_id')
    if (type(cid) is int and 1 <= cid <= CARD_COUNT
            and cid in getattr(project, 'cards', {})
            and cid != metadata.get('ps1_god_type_test_card_id')
            and 0 <= int(project.get(cid)['tipo_id']) < 20):
        return cid
    return None


def ps1_unwritable_numeric_edits(project) -> list[str]:
    """Recusa edição numérica que o gerador anterior ignorava silenciosamente."""
    errors=[]
    native_profile=ps1_supports_god24(project)
    for key, fields in sorted(getattr(project,'edits',{}).items(),key=lambda pair:int(pair[0])):
        cid=int(key)
        if cid < 1 or cid > CARD_COUNT or not (set(fields)&set(NUMERIC)):
            continue
        current=project.get(cid)
        if current.get('virtual'):
            continue
        typ=int(current['tipo_id'])
        attr=int(current['atributo_id'])
        name=str(current.get('nome') or '')
        if typ == GOD_TYPE_ID and not native_profile:
            errors.append(f'Carta #{cid:03d} {name}: God 24 no PS1 exige '
                          'o executável do perfil Drop x15 vinculado ao projeto.')
        elif typ > GOD_TYPE_ID:
            errors.append(f'Carta #{cid:03d} {name}: tipo {typ} incompatível com o motor PS1.')
        if attr > 5:
            errors.append(
                f'Carta #{cid:03d} {name}: atributo {attr} não é suportado '
                'na exportação retail PS1.'
            )
        stars = tuple(int(current.get(key, 0)) for key in GUARDIAN_FIELDS)
        if any(not 0 <= star <= SUPREME for star in stars):
            errors.append(f'Carta #{cid:03d} {name}: código de Guardian Star inválido para o PS1.')
        elif SUPREME in stars and not native_profile:
            errors.append(f'Carta #{cid:03d} {name}: Supreme no PS1 exige o BIN original Drop x15 '
                          'reconhecido pelo Studio. A estrela continua salva no projeto.')
    return errors


def check_card_edit(row: dict):
    cleaned = {}
    for key in (*FIELDS, 'modelo_ps1_id', 'subtipo_id'):
        if key not in row:
            continue
        val = row[key]
        if key == 'subtipo_id':
            # Sub-tipo: o monstro também conta como este tipo para bônus e equipamentos.
            value = -1 if val in (None, '') else _bounded_int(val, 'Sub-tipo', -1, 24)
            if value in (20, 21, 22, 23):
                raise ModError('Sub-tipo: escolha um tipo de monstro (ou Nenhum).')
            cleaned[key] = value
        elif key == 'cor_nome':
            color = str(val).strip().upper()
            if not re.fullmatch(r'#[0-9A-F]{6}', color):
                raise ModError('cor_nome: escolha uma cor RGB válida (#RRGGBB)')
            cleaned[key] = color
        elif key == 'raridade':
            try:
                cleaned[key] = validate_rarity(val)
            except ValueError as exc:
                raise ModError(str(exc)) from exc
        elif key in ('nome', 'descricao'):
            if len(str(val)) > (100 if key == 'nome' else 2000):
                raise ModError(f'{key}: texto muito longo')
            cleaned[key] = str(val)
        elif key == 'modelo_ps1_id':
            cleaned[key] = _bounded_int(val, key, 1, CARD_COUNT)
        elif key in ('ataque', 'defesa'):
            cleaned[key] = simulation_nonnegative_int(val, key)
        elif key == 'tipo_id':
            cleaned[key] = _bounded_int(val, key, 0, 31)
        elif key == 'atributo_id':
            cleaned[key] = _bounded_int(val, key, 0, 15)
        elif key == 'nivel':
            cleaned[key] = _bounded_int(val, key, 0, 15)
        else:
            cleaned[key] = _bounded_int(val, key, 0, SUPREME)
    return cleaned


def _effect_filter(entry, *, monsters_only=False):
    kind = _bounded_int(entry.get('tipo_id', -1), 'Tipo', -1, 24)
    if monsters_only and 20 <= kind <= 23:
        raise ModError('Escolha um tipo de monstro ou Todos os tipos.')
    attribute = _bounded_int(entry.get('atributo_id', -1), 'Atributo', -1, 15)
    combination = entry.get('combinar_filtros', 'e')
    if combination not in FILTER_COMBINATIONS:
        raise ModError('Escolha como combinar tipo e atributo.')
    result = {'tipo_id': kind}
    if attribute != -1:
        result['atributo_id'] = attribute
        if combination == 'ou' and kind != -1:
            result['combinar_filtros'] = 'ou'
    return result


def check_effect(entry: dict):
    """Valida efeitos versionados, mantendo compatibilidade com projetos v0.7.x."""
    from .continuous import EFFECT_ACTIONS, EQUIPMENT_ACTIONS
    event, action, target = entry.get('evento'), entry.get('acao'), entry.get('alvo')
    if event not in EVENTS or action not in ACTIONS or target not in TARGETS:
        raise ModError('Efeito: evento, ação ou alvo inválidos')
    note = str(entry.get('observacao',''))[:500]
    if action in MONSTER_PASSIVE_ACTIONS:
        if event != 'continuo' or target != 'proprio':
            raise ModError('Habilidade de criatura exige "Enquanto no campo" e alvo próprio')
        amount = _bounded_int(entry.get('valor',0), 'valor da habilidade', 0, 3)
        if action == 'ataques_multiplos' and amount not in (2,3):
            raise ModError('Ataques múltiplos devem ser 2x ou 3x')
        if action != 'ataques_multiplos' and amount:
            raise ModError('Habilidade de proteção/combate não usa valor numérico')
        return {'evento':event,'acao':action,'alvo':target,'valor':amount,'observacao':note}
    if action == 'vinculo_vida':
        if event != 'atacar' or target != 'proprio':
            raise ModError('Vínculo com Vida exige Ao atacar e alvo próprio/controlador.')
        if str(entry.get('valor', 0)) != '0':
            raise ModError('Vínculo com Vida usa o ATK efetivo; não informe valor fixo.')
        return {'evento': event, 'acao': action, 'alvo': target, 'valor': 0, 'observacao': note}
    if action == 'perder_lp_por_ataque':
        if event != 'atacar' or target != 'proprio':
            raise ModError('Perda de LP exige evento "Ao atacar" e alvo próprio')
        amount = positive_int(entry.get('valor'), 'custo de LP por ataque')
        return {'evento':event,'acao':action,'alvo':target,'valor':amount,'observacao':note}
    if action == 'sem_limite_deck':
        if event != 'regra_deck' or target != 'proprio' or str(entry.get('valor',0)) != '0':
            raise ModError('Sem limite de cópias é regra de deck sem valor numérico')
        return {'evento':event,'acao':action,'alvo':target,'valor':0,'observacao':note}
    if action == 'limite_copias_deck':
        if event != 'regra_deck' or target != 'proprio':
            raise ModError('Limite personalizado exige regra de deck e alvo próprio')
        amount = _bounded_int(entry.get('valor'), 'limite de cópias', 0, 40)
        return {'evento':event,'acao':action,'alvo':target,'valor':amount,'observacao':note}
    if event == 'regra_deck':
        raise ModError('Evento de deck exclusivo das regras de cópias')
    if action in ENTRY_EFFECTS:
        grows = action == ENTRY_GROW
        if event != ENTRY_EFFECTS[action] or target != ('proprio' if grows else 'aliados_tipo'):
            raise ModError('Gatilho ou destinatário incompatível com o marcador de entrada.')
        attack = simulation_nonnegative_int(entry.get('valor', 0), 'ATK do marcador')
        raw_defense = entry.get('valor_def')
        defense = (attack if raw_defense is None or not str(raw_defense).strip()
                   else simulation_nonnegative_int(raw_defense, 'DEF do marcador'))
        if not (attack or defense):
            raise ModError('Informe um valor de ATK ou DEF para o marcador.')
        scope = entry.get('escopo', 'todos' if grows else 'inimigos')
        if scope not in SCOPES:
            raise ModError('Escolha os lados afetados pelo marcador.')
        return {'evento': event, 'acao': action, 'alvo': target, **_effect_filter(entry, monsters_only=True),
                'valor': attack, 'valor_def': defense, 'escopo': scope, 'observacao': note}
    if event == ENTRY_TYPE_EVENT:
        raise ModError('Use o efeito de marcador por entrada com este gatilho.')
    if action == 'bonus_por_carta_id':
        if event != 'continuo' or target != 'proprio':
            raise ModError('Bônus por carta exige gatilho contínuo e alvo próprio')
        ref = positive_int(entry.get('carta_referencia_id'), 'Carta de referência')
        atk = simulation_nonnegative_int(entry.get('valor',0),'Bônus de ATK')
        defense = simulation_nonnegative_int(entry.get('valor_def',0),'Bônus de DEF')
        if atk==0 and defense==0:
            raise ModError('Informe bônus de ATK ou DEF')
        source = str(entry.get('origem_contagem','campo'))
        if source not in ('campo','deck','mao','cemiterio'):
            raise ModError('Escolha campo, deck, mão ou cemitério')
        scope = str(entry.get('escopo','aliados'))
        if scope not in SCOPES:
            raise ModError('Escopo inválido')
        return {'evento':event,'acao':action,'alvo':target,'valor':atk,
                'valor_def':defense, 'carta_referencia_id':ref,
                'origem_contagem':source,'escopo':scope,'observacao':note}
    if action in EFFECT_ACTIONS:
        if event != 'continuo':
            raise ModError('Efeitos de aura/deck precisam do gatilho contínuo')
        required = 'aliados_tipo' if action == 'aura_tipo' else 'proprio'
        if target != required:
            raise ModError(f'Efeito contínuo exige alvo: {required}')
        atk = simulation_nonnegative_int(entry.get('valor', 0), 'Bônus ATK')
        defense = simulation_nonnegative_int(entry.get('valor_def', 0), 'Bônus DEF')
        if atk == 0 and defense == 0:
            raise ModError('Bônus contínuo precisa aumentar ATK ou DEF')
        scope = str(entry.get('escopo','aliados'))
        if scope not in SCOPES:
            raise ModError('Escopo inválido')
        return {'evento':event,'acao':action,'alvo':target,'valor':atk,
                'valor_def':defense,'escopo':scope,'observacao':note, **_effect_filter(entry)}
    if action in EQUIPMENT_ACTIONS:
        if event != 'equipado' or target != 'monstro_equipado':
            raise ModError('Equipamentos exigem gatilho "Enquanto equipado" e alvo equipado')
        amount = simulation_nonnegative_int(entry.get('valor',0), 'ATK do equipamento')
        if action == 'equip_atk' and amount == 0:
            raise ModError('Equipamento de ATK requer valor maior que zero')
        if action != 'equip_atk' and amount:
            raise ModError('Equipamento de proteção não utiliza valor numérico')
        return {'evento':event,'acao':action,'alvo':target,'valor':amount,'observacao':note}
    if action in ENTRY_SPELL_ACTIONS:
        if event != 'invocar':
            raise ModError('Esse efeito só pode ser acionado ao entrar em campo')
        correct = 'proprio' if action == 'mudar_terreno' else 'inimigo'
        if target != correct:
            raise ModError('Alvo incompatível com o efeito selecionado')
        if action == 'espadas_reveladoras':
            amount = _bounded_int(entry.get('valor'), 'turnos das Espadas', 1, 3)
        elif action == 'mudar_terreno':
            amount = _bounded_int(entry.get('valor', 0), 'terreno', 0, 6)
        else:
            if str(entry.get('valor', 0)) != '0':
                raise ModError('Esse efeito de entrada não usa valor numérico')
            amount = 0
        return {'evento':event,'acao':action,'alvo':target,'valor':amount,'observacao':note}
    if event in ('continuo','equipado'):
        raise ModError('Esse efeito requer gatilho de ativação, não contínuo/equipado')
    if action in ONCE_ACTIONS:
        if event != 'invocar' and action != 'dano_monstro_alvo':
            raise ModError('Esse efeito só pode ser acionado ao entrar em campo')
        correct = {'cura_lp_deck_tipo':'proprio','dano_lp_deck_tipo':'inimigo',
                   'descartar_alvo':'inimigo','dano_monstro_alvo':'monstro_alvo'}[action]
        if target != correct:
            raise ModError('Alvo incompatível com o efeito selecionado')
        amount = (_bounded_int(entry.get('valor'), 'cartas descartadas', 1, 5)
                  if action == 'descartar_alvo' else positive_int(entry.get('valor'), 'valor do efeito'))
        item = {'evento':event,'acao':action,'alvo':target,'valor':amount,'observacao':note}
        if action in DECK_ACTIONS:
            item['tipo_id'] = _bounded_int(entry.get('tipo_id',-1),'Tipo do deck',-1,24)
        if action == 'dano_monstro_alvo':
            item['tipo_id'] = _bounded_int(entry.get('tipo_id',-1),'Tipo do monstro alvo',-1,24)
        return item
    if target in ('aliados_tipo','monstro_alvo','monstro_equipado'):
        raise ModError('Alvo não permitido para efeito comum')
    amount = positive_int(entry.get('valor'), 'valor do efeito')
    return {'evento':event, 'acao':action, 'alvo':target, 'valor':amount,'observacao':note}


class Project:
    def __init__(self, folder: Path, metadata: dict, edits=None, effects=None, arts=None):
        self.folder = Path(folder)
        self.metadata = metadata
        self.edits: dict[str,dict] = edits or {}
        self.effects: dict[str,list] = effects or {}
        self.arts: dict[str,str] = arts or {}
        self.new_cards: dict[str,dict] = dict(metadata.get('novas_cartas',{}))
        self.cards: dict[int,dict] = {}
        self.fusions: list[dict] = []
        self.imported_notes: list[str] = []
        self._load_base()

    @classmethod
    def create(cls, folder: Path, name: str):
        if not name.strip():
            raise ModError('Nome do projeto obrigatório')
        folder = Path(folder)
        if (folder / 'projeto.json').exists():
            raise ModError('Já existe um projeto nesta pasta; use Abrir projeto')
        folder.mkdir(parents=True, exist_ok=True)
        obj = cls(folder, {'schema':SCHEMA_VERSION, 'nome':name.strip()[:100], 'created':_timestamp(),
                          'updated':_timestamp(), 'target':'PS1 SLUS-01411',
                          'fusion_policy':'readonly_stock', 'base_sha256':{}, 'base_source':''})
        obj.save()
        return obj

    DUPLICATE_SKIP = ('exportacao', 'backups', '__pycache__')

    def duplicate(self, folder: Path, name: str) -> 'Project':
        """Copia o projeto (base, artes, menu, traduções...) para outra pasta com outro nome.

        Não copia exportações nem backups. Caminhos gravados no projeto que apontam para
        dentro da pasta antiga passam a apontar para a nova; o BIN base continua o mesmo.
        """
        name = name.strip()
        if not name:
            raise ModError('Nome do projeto obrigatório')
        source = self.folder.resolve()
        target = Path(folder).resolve()
        if target == source or source in target.parents:
            raise ModError('Escolha uma pasta fora do projeto atual.')
        if target.exists() and any(target.iterdir()):
            raise ModError(f'A pasta {target} já existe e não está vazia.')
        self.save()
        shutil.copytree(source, target, dirs_exist_ok=True,
                        ignore=lambda _dir, names: [n for n in names if n in self.DUPLICATE_SKIP])
        data = json.loads((target / 'projeto.json').read_text(encoding='utf-8'))

        prefixes = {str(source), str(self.folder)}
        prefixes |= {p.replace('\\', '/') for p in prefixes} | {p.replace('/', '\\') for p in prefixes}

        def moved(value):
            if isinstance(value, dict):
                return {k: moved(v) for k, v in value.items()}
            if isinstance(value, list):
                return [moved(v) for v in value]
            if isinstance(value, str):
                for prefix in sorted(prefixes, key=len, reverse=True):
                    if value.lower().startswith(prefix.lower()) and (
                            len(value) == len(prefix) or value[len(prefix)] in '\\/'):
                        rest = value[len(prefix):].lstrip('\\/')
                        return str(target / Path(rest.replace('\\', '/'))) if rest else str(target)
            return value

        data = moved(data)
        data['nome'] = name[:100]
        data['created'] = data['updated'] = _timestamp()
        data['copiado_de'] = {'nome': self.metadata.get('nome', ''), 'pasta': str(source)}
        _write_json_atomic(target / 'projeto.json', data)
        return Project.open(target)

    @classmethod
    def open(cls, folder: Path):
        folder = Path(folder)
        path = folder / 'projeto.json'
        if not path.is_file():
            raise ModError(f'Não há projeto.json em {folder}')
        data = json.loads(path.read_text(encoding='utf-8'))
        if data.get('schema') != SCHEMA_VERSION:
            raise ModError('Versão do projeto incompatível')
        return cls(folder, data, data.get('edicoes',{}), data.get('efeitos',{}), data.get('artes',{}))

    def save(self):
        self.metadata['updated'] = _timestamp()
        data = dict(self.metadata)
        data['edicoes'] = self.edits
        data['efeitos'] = self.effects
        data['artes'] = self.arts
        data['novas_cartas'] = self.new_cards
        current = self.folder / 'projeto.json'
        # Backup rotativo: recupera uma edição acidental sem copiar a ISO.
        if current.is_file():
            backups = self.folder / 'backups'
            backups.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_%f')
            shutil.copy2(current, backups / f'projeto_{stamp}.json')
            for old in sorted(backups.glob('projeto_*.json'))[:-15]:
                old.unlink()
        _write_json_atomic(current, data)

    def _load_base(self):
        file = self.folder / 'base' / 'cartas.csv'
        self.cards = {}
        if file.is_file():
            for row in _read_csv(file):
                cid = positive_int(row.get('id'), 'ID da carta')
                if cid in self.cards:
                    raise ModError(f'Carta repetida: {cid}')
                self.cards[cid] = row
        fusions = self.folder / 'base' / 'fusoes.csv'
        for key, card in self.new_cards.items():
            cid = positive_int(key, 'ID da nova carta')
            if cid in self.cards:
                raise ModError(f'ID de carta adicional duplicado: {cid}')
            self.cards[cid] = dict(card)
        self.fusions = _read_csv(fusions) if fusions.exists() else []
        meta = self.folder / 'base' / 'resumo.json'
        self.imported_notes = json.loads(meta.read_text(encoding='utf-8')).get('warnings',[]) if meta.exists() else []

    @property
    def original_ids(self):
        return {cid for cid in self.cards if cid <= CARD_COUNT and not self.cards[cid].get('virtual')}

    def _check_retail_ids(self):
        overlap = set(range(1, CARD_COUNT + 1)).intersection(map(int, self.new_cards))
        if overlap:
            raise ModError(f'A imagem já usa o ID #{min(overlap)} de uma carta criada neste projeto.')

    def import_tables(self, source: Path):
        source = Path(source)
        if not (source / 'cartas.csv').is_file() or not (source / 'fusoes.csv').is_file():
            raise ModError('Selecione a pasta com cartas.csv E fusoes.csv (ex.: analysis\\tabelas)')
        rows = _read_csv(source / 'cartas.csv')
        ids = [positive_int(row.get('id'), 'ID da carta') for row in rows]
        if len(set(ids)) != len(ids) or not set(range(1, CARD_COUNT+1)).issubset(ids):
            raise ModError('A base deve conter os IDs originais 1–722 e IDs adicionais únicos.')
        overlap = set(ids).intersection(map(int, self.new_cards))
        if overlap:
            raise ModError(f'O CSV contém o ID #{min(overlap)} de uma carta já criada no projeto.')
        if self.original_ids and (self.edits or self.effects):
            raise ModError('Projeto já editado: crie outro projeto para trocar a base')
        base = self.folder / 'base'
        base.mkdir(parents=True, exist_ok=True)
        stale_exe = base / 'source_SLUS_014.11'
        if stale_exe.is_file():
            stale_exe.unlink()
        for name in ('cartas.csv','fusoes.csv','equipamentos.csv','rituais.csv','decks_drops.csv',
                     'resumo_duelistas.csv','decks_iniciais.csv','senhas.csv','resumo.json'):
            f = source / name
            if f.is_file() and f.resolve() != (base / name).resolve():
                shutil.copy2(f, base / name)
        self._load_base()
        self.metadata['base_source'] = str(source.resolve())
        self.metadata['base_sha256'] = {'cartas':sha256(base/'cartas.csv'),
                                        'fusoes':sha256(base/'fusoes.csv') if (base/'fusoes.csv').exists() else None}
        # Auto-detecta o executável ao lado das tabelas, sem sobrescrever nada.
        for candidate in (source.parent/'extracted'/'SLUS_014.11', source.parent.parent/'extracted'/'SLUS_014.11'):
            if candidate.is_file():
                self.attach_executable(candidate)
                break
        self.save()

    def import_disc(self, path: Path):
        self._check_retail_ids()
        if self.original_ids and (self.edits or self.effects):
            raise ModError('Não substitua uma base editada. Crie um novo projeto')
        with DiscReader(path) as reader:
            names = {x.path.upper():x for x in reader.files() if not x.is_dir}
            if not {'SLUS_014.11','DATA/WA_MRG.MRG'}.issubset(names):
                raise ModError('Este disco não contém SLUS_014.11 e DATA/WA_MRG.MRG')
            slus = b''.join(reader.read_entry(names['SLUS_014.11']))
            wa = b''.join(reader.read_entry(names['DATA/WA_MRG.MRG']))
        from .ps1_expansion import require_original_source
        require_original_source(slus)
        results, notes = decode_all(slus, wa)
        if len(results['cartas']) != CARD_COUNT:
            raise ModError('Extração não retornou 722 cartas')
        base = self.folder/'base'
        base.mkdir(exist_ok=True)
        for key, rows in results.items():
            _write_csv(base/(key+'.csv'), rows)
        _write_json_atomic(base/'resumo.json', {'source':str(path), 'warnings':notes,
                'source_sha256':{'SLUS_014.11':hashlib.sha256(slus).hexdigest(),
                                 'DATA/WA_MRG.MRG':hashlib.sha256(wa).hexdigest()}})
        (base/'source_SLUS_014.11').write_bytes(slus)
        self._load_base()
        self.metadata['base_source'] = str(Path(path).resolve())
        self.metadata['base_sha256'] = {'cartas':sha256(base/'cartas.csv'),
                                        'fusoes':sha256(base/'fusoes.csv'),
                                        'slus':hashlib.sha256(slus).hexdigest()}
        self.save()

    def extract_complete(self, source: Path, progress=None):
        """Extrai textos e imagens da própria imagem do jogo ou da pasta extraída.

        Usa somente arquivos locais; garante que SLUS/tabelas pertencem à
        mesma base. As receitas de fusão ficam somente leitura.
        """
        from .deep_extract import (extract_texts, export_visuals, write_semicolon_csv,
                                   prepare_full_catalog, build_full_report, ExtractionError)
        self._check_retail_ids()
        source=Path(source)
        if progress:progress('Lendo os arquivos do jogo (somente leitura)...')
        raw_files=[]
        if source.is_dir():
            exe_candidates=[source/'SLUS_014.11',source/'extracted'/'SLUS_014.11',source/'analysis'/'extracted'/'SLUS_014.11']
            wa_candidates=[source/'DATA'/'WA_MRG.MRG',source/'WA_MRG.MRG',
                           source/'extracted'/'DATA'/'WA_MRG.MRG',source/'analysis'/'extracted'/'DATA'/'WA_MRG.MRG']
            exe_path=next((p for p in exe_candidates if p.is_file()),None)
            wa_path=next((p for p in wa_candidates if p.is_file()),None)
            if not exe_path or not wa_path:
                raise ModError('Pasta incorreta: selecione a pasta com SLUS_014.11 e DATA/WA_MRG.MRG (ou a pasta analysis que contém extracted).')
            slus=exe_path.read_bytes(); wa=wa_path.read_bytes()
            raw_files=[{'arquivo':'SLUS_014.11','tamanho':len(slus),'sha256':hashlib.sha256(slus).hexdigest()},
                       {'arquivo':'DATA/WA_MRG.MRG','tamanho':len(wa),'sha256':hashlib.sha256(wa).hexdigest()}]
        else:
            with DiscReader(source) as disc:
                entries={i.path.upper():i for i in disc.files() if not i.is_dir}
                if not {'SLUS_014.11','DATA/WA_MRG.MRG'}.issubset(entries):
                    raise ModError('Imagem não possui SLUS_014.11 e DATA/WA_MRG.MRG')
                slus=b''.join(disc.read_entry(entries['SLUS_014.11']))
                wa=b''.join(disc.read_entry(entries['DATA/WA_MRG.MRG']))
                raw_files=[{'arquivo':e.path,'tamanho':e.size,'extent_lba':e.extent}
                           for e in entries.values()]
        if not slus.startswith(b'PS-X EXE'):
            raise ModError('A base extraída não possui cabeçalho PS-X EXE válido')
        from .ps1_expansion import require_original_source
        require_original_source(slus)
        if self.original_ids:
            from .tables import decode_cards
            checked,_=decode_cards(slus)
            if {row['id'] for row in checked} != self.original_ids:
                raise ModError('O SLUS selecionado possui quantidade de cartas diferente do projeto')
            for item in checked:
                existing=self.cards[item['id']]
                if (str(existing.get('valor_hex','')).upper()!=item['valor_hex'] or
                    int(existing.get('nivel',-1))!=item['nivel'] or
                    int(existing.get('atributo_id',-1))!=item['atributo_id']):
                    raise ModError(f'O arquivo SLUS é de outra base! Divergência na carta #{item["id"]:03d}. Não extraí para evitar misturar MODs.')
            source_exe=self.folder/'base'/'source_SLUS_014.11'
            if source_exe.exists() and hashlib.sha256(source_exe.read_bytes()).digest()!=hashlib.sha256(slus).digest():
                raise ModError('O executável informado não corresponde ao SLUS vinculado anteriormente. Crie outro projeto para essa versão.')
        else:
            # Se o projeto não tem cartas, importa os dados básicos primeiro.
            tables,notes=decode_all(slus,wa)
            base=self.folder/'base'
            base.mkdir(parents=True,exist_ok=True)
            for k,rows in tables.items():_write_csv(base/(k+'.csv'),rows)
            _write_json_atomic(base/'resumo.json',{'warnings':notes,
                'source_sha256':{'SLUS_014.11':hashlib.sha256(slus).hexdigest(),
                                 'DATA/WA_MRG.MRG':hashlib.sha256(wa).hexdigest()}})
            (base/'source_SLUS_014.11').write_bytes(slus)
            self._load_base()
            self.metadata['base_source']=str(source.resolve())
            self.metadata['base_sha256']={'cartas':sha256(base/'cartas.csv'),'fusoes':sha256(base/'fusoes.csv'),
                                          'slus':hashlib.sha256(slus).hexdigest()}
        # Mesmo para projetos importados por CSV, se um SHA do WA foi registrado, respeite-o.
        info=self.folder/'base'/'resumo.json'
        if info.is_file():
            summary=json.loads(info.read_text(encoding='utf-8'))
            expected=(summary.get('source_sha256') or {}).get('DATA/WA_MRG.MRG')
            if expected and expected.lower()!=hashlib.sha256(wa).hexdigest():
                raise ModError('WA_MRG.MRG diferente do arquivo usado para extrair as tabelas. Imagem não misturada.')
            if not expected and self.fusions:
                # Projeto importado de CSV: só associar hash do WA se as
                # receitas da imagem candidata forem IDÊNTICAS às do projeto.
                live,_warnings=decode_all(slus,wa)
                columns=('material_1','material_2','resultado','possivel_glitch')
                imported=sorted(tuple(str(row.get(key,'')) for key in columns) for row in self.fusions)
                extracted=sorted(tuple(str(row.get(key,'')) for key in columns) for row in live['fusoes'])
                if imported!=extracted:
                    raise ModError('WA_MRG.MRG da imagem diverge das fusões originais do projeto. '
                                   'Importação bloqueada para evitar misturar MODs.')
        if progress:progress('Decodificando nomes, descrições, diálogos e demais textos...')
        from .tables import decode_passwords, decode_starters
        _write_csv(self.folder/'base'/'decks_iniciais.csv', decode_starters(wa))
        _write_csv(self.folder/'base'/'senhas.csv', decode_passwords(wa))
        results,warnings=extract_texts(slus)
        base=self.folder/'base'
        staging=base/'_extracao_em_andamento'
        import shutil
        if staging.exists(): shutil.rmtree(staging)
        staging.mkdir(parents=True)
        try:
            for k,v in results.items():write_semicolon_csv(staging/(k+'.csv'),v)
            if progress:progress('Extraindo artes, miniaturas e retratos do disco...')
            visualstats,manifest,visualwarn=export_visuals(wa,staging/'visuais',include_strips=True,progress=progress)
            warnings+=visualwarn
            (staging/'manifesto_imagens.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf-8')
            # Indexações de dados: relações com nomes ficam separadas para não
            # sobrescrever as tabelas brutas nem modificar as receitas originais.
            if progress:progress('Cruzando fusões, equipamentos, rituais e pools...')
            txt={int(r['id']):r for r in results['nomes_descricoes']}
            def label(cid):
                try:return txt[int(cid)].get('nome','')
                except (KeyError,ValueError,TypeError):return ''
            named_tables={}
            for kind,columns in [('fusoes',('material_1','material_2','resultado')),
                                 ('equipamentos',('equipamento_id','monstro_id')),
                                 ('rituais',('ritual_id','tributo_1','tributo_2','tributo_3','resultado')),
                                 ('decks_drops',('carta_id',)),('senhas',('carta_id',))]:
                src=base/(kind+'.csv')
                if not src.exists():continue
                transformed=[]
                for original in _read_csv(src):
                    row=dict(original)
                    for field in columns:row[field+'_nome']=label(row.get(field))
                    if kind=='decks_drops':
                        row['probabilidade_teorica_pct']=''
                        try:
                            if int(row['peso'])>=0:row['probabilidade_teorica_pct']=round(100*int(row['peso'])/2048,6)
                        except (ValueError,KeyError):pass
                    transformed.append(row)
                named_tables[kind]=len(transformed)
                write_semicolon_csv(staging/(kind+'_nomeado.csv'),transformed)
            metrics=results['metricas_texto'][0]
            stats=build_full_report(base,results,metrics,visualstats,warnings,
                                    {'local':str(source.resolve()),'arquivos':raw_files,
                                     'sha256_slus':hashlib.sha256(slus).hexdigest(),
                                     'sha256_wa_mrg':hashlib.sha256(wa).hexdigest()})
            stats['indexacoes_nomeadas']=named_tables
            stats['artefatos_csv']=[x.name for x in sorted(staging.glob('*.csv'))]
            (staging/'relatorio_completo.json').write_text(json.dumps(stats,ensure_ascii=False,indent=2),encoding='utf-8')
            target=base/'extracao_completa'
            if target.exists():
                backup=base/'extracao_completa_anterior'
                if backup.exists():shutil.rmtree(backup)
                target.replace(backup)
            staging.replace(target)
            # Só enriquecer nomes após criar todas as saídas da extração.
            enrichment=prepare_full_catalog(base,results['nomes_descricoes'])
            stats['enriquecimento_cartas']=enrichment
            (target/'relatorio_completo.json').write_text(json.dumps(stats,ensure_ascii=False,indent=2),encoding='utf-8')
            self._load_base()
            # A extração completa verificou SLUS e WA; registrar a origem
            # mesmo quando o projeto veio inicialmente de CSVs sem hashes.
            summary_file=base/'resumo.json'
            summary=json.loads(summary_file.read_text(encoding='utf-8')) if summary_file.exists() else {}
            hashes=summary.setdefault('source_sha256',{})
            hashes['SLUS_014.11']=hashlib.sha256(slus).hexdigest()
            hashes['DATA/WA_MRG.MRG']=hashlib.sha256(wa).hexdigest()
            _write_json_atomic(summary_file,summary)
            original_slus=base/'source_SLUS_014.11'
            if not original_slus.exists():original_slus.write_bytes(slus)
            self.metadata['base_sha256']['slus']=hashes['SLUS_014.11']
            self.metadata['base_sha256']['cartas']=sha256(base/'cartas.csv')
            self.metadata['deep_extraction']={'completed':_timestamp(),'results_path':str(target),
                'names':metrics['nomes_cartas'],'descriptions':metrics['descricoes_cartas'],
                'arts':visualstats['artes'],'thumbnails':visualstats['miniaturas'],
                'portraits':visualstats['retratos'],'warnings':len(warnings)}
            self.save()
            if progress:progress('Extração concluída. Verifique o relatório detalhado.')
            return stats
        except Exception:
            if staging.exists():shutil.rmtree(staging)
            raise

    def attach_executable(self, path: Path):
        self._check_retail_ids()
        path = Path(path)
        raw = path.read_bytes()
        if not raw.startswith(b'PS-X EXE') or len(raw) < (LEVEL_ADDR-EXE_DELTA + CARD_COUNT+1):
            raise ModError('Executável não é um PS-X EXE válido para SLUS-01411')
        from .ps1_expansion import require_original_source
        require_original_source(raw)
        # Conferir o hash do relatório, se existir, antes de comparar cada carta.
        summary = self.folder/'base'/'resumo.json'
        if summary.exists():
            info = json.loads(summary.read_text(encoding='utf-8'))
            expected = info.get('source_sha256', {}).get('SLUS_014.11')
            if expected and hashlib.sha256(raw).hexdigest() != expected:
                raise ModError('Este SLUS não corresponde ao hash usado na extração das tabelas')
        # As cartas adicionais existem no projeto e ficam fora da tabela original.
        for cid, card in self.cards.items():
            if cid > CARD_COUNT:
                continue
            pos = STATS_ADDR - EXE_DELTA + (cid-1)*4
            value = struct.unpack_from('<I', raw, pos)[0]
            if f'{value:08X}' != card['valor_hex'].upper():
                raise ModError(f'SLUS diferente das tabelas na carta #{cid:03}')
            lv_attr = raw[LEVEL_ADDR - EXE_DELTA + cid]
            if lv_attr != ((int(card['atributo_id']) << 4) | int(card['nivel'])):
                raise ModError(f'SLUS diferente das tabelas (nível/atributo) na carta #{cid:03}')
        dest = self.folder/'base'/'source_SLUS_014.11'
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.resolve() != path.resolve():
            shutil.copy2(path, dest)
        self.metadata['base_sha256']['slus'] = hashlib.sha256(raw).hexdigest()
        self.save()

    def get(self, cid: int):
        if cid not in self.cards:
            raise ModError(f'Carta #{cid} não encontrada')
        base = dict(self.cards[cid])
        base.setdefault('nome', '')
        base.setdefault('descricao', '')
        base.setdefault('cor_nome', DEFAULT_NAME_COLOR)
        base.setdefault('raridade', DEFAULT_RARITY)
        base.update(self.edits.get(str(cid),{}))
        return base

    def next_card_id(self) -> int:
        cid = CARD_COUNT + 1
        while cid in self.cards:
            cid += 1
        return cid

    def add_card(self, copy_from: int | None = None, *, name: str | None = None,
                 type_id: int | None = None, card_id: int | None = None,
                 native_model_id: int | None = None) -> int:
        """Cria uma carta Studio a partir de um modelo ou em branco."""
        if copy_from is not None and copy_from not in self.cards:
            raise ModError('Escolha uma carta válida para servir como modelo.')
        cid = self.next_card_id() if card_id is None else positive_int(card_id, 'ID da nova carta')
        if cid in self.cards:
            raise ModError(f'O ID #{cid} já pertence a outra carta.')
        source = self.get(copy_from) if copy_from is not None else dict.fromkeys(NUMERIC, 0)
        numeric = {key: source[key] for key in NUMERIC}
        if type_id is not None:
            numeric['tipo_id'] = type_id
        card = check_card_edit({'nome': name or f'Nova carta {cid}'[:100], 'descricao': '',
                                'cor_nome': DEFAULT_NAME_COLOR, 'raridade': DEFAULT_RARITY, **numeric})
        card.update({'id':cid, 'modelo_base_id':copy_from, 'virtual':True})
        if native_model_id is not None:
            from .ps1_expansion import model_candidates
            native_model_id = positive_int(native_model_id, 'Modelo PS1')
            if native_model_id not in model_candidates(self, card['tipo_id']):
                raise ModError('Escolha um modelo PS1 compatível com o tipo da nova carta.')
            card['modelo_ps1_id'] = native_model_id
        self.cards[cid] = card
        self.new_cards[str(cid)] = card
        try:
            self.save()
        except Exception:
            self.cards.pop(cid,None)
            self.new_cards.pop(str(cid),None)
            raise
        return cid

    def set_card(self, cid: int, fields: dict):
        self.apply_many({cid: fields})

    def apply_many(self, card_changes: dict[int, dict], effect_changes: dict[int, list] | None = None):
        """Valida tudo antes e salva uma única vez (com apenas um backup).

        Nenhuma edição é gravada em arquivos do PS1. Se salvar falhar, restaura
        o estado anterior em memória, sem perder a possibilidade de retentar.
        """
        staged_edits = {k: dict(v) for k, v in self.edits.items()}
        staged_effects = {k: [dict(v) for v in arr] for k, arr in self.effects.items()}
        for cid, values in card_changes.items():
            if cid not in self.cards:
                raise ModError(f'Carta #{cid} não carregada')
            cleaned = check_card_edit(values)
            base = dict(self.cards[cid])
            base.setdefault('cor_nome', DEFAULT_NAME_COLOR)
            base.setdefault('raridade', DEFAULT_RARITY)
            diff = staged_edits.get(str(cid), {})
            for key, value in cleaned.items():
                baseline = (int(base.get(key, -1)) if key == 'subtipo_id'
                            else int(base[key]) if key in NUMERIC else base.get(key, ''))
                if baseline == value:
                    diff.pop(key, None)
                else:
                    diff[key] = value
            if diff:
                staged_edits[str(cid)] = diff
            else:
                staged_edits.pop(str(cid), None)
        for cid, effects in (effect_changes or {}).items():
            if cid not in self.cards:
                raise ModError(f'Carta #{cid} não carregada para efeitos')
            validated = [check_effect(e) for e in effects]
            if validated:
                staged_effects[str(cid)] = validated
            else:
                staged_effects.pop(str(cid), None)
        old_edits, old_effects = self.edits, self.effects
        self.edits, self.effects = staged_edits, staged_effects
        try:
            self.save()
        except Exception:
            self.edits, self.effects = old_edits, old_effects
            raise

    def art_path(self, cid: int) -> Path | None:
        relative = self.arts.get(str(cid))
        path = (self.folder / relative if relative else self.folder /
                'base' / 'extracao_completa' / 'visuais' / 'cartas' / f'{cid:03d}.png')
        return path if path.is_file() else None

    def attach_art(self, cid: int, path: Path):
        """Guarda a imagem de origem no projeto, nunca modifica o arquivo externo.

        Outros formatos são convertidos a PNG sem filtros (Pillow). A otimização
        real acontece na conversão PS1 e a prévia usa os mesmos bytes.
        """
        if cid not in self.cards:
            raise ModError('Carta não carregada')
        path = Path(path)
        supported = ('.png', '.jpg', '.jpeg', '.webp', '.bmp', '.tif', '.tiff')
        if path.suffix.lower() not in supported or not path.is_file():
            raise ModError('Selecione PNG, JPG, WEBP, BMP ou TIFF.')
        if path.stat().st_size > 200 * 1024 * 1024:
            raise ModError('Arquivo de imagem maior que 200 MB.')
        from .ps1_image_optimizer import ImageOptions
        from dataclasses import asdict
        folder = self.folder / 'assets' / 'cartas'
        folder.mkdir(parents=True, exist_ok=True)
        dest = folder / f'{cid:03d}.png'
        if path.resolve() != dest.resolve():
            temp = folder / f'.{cid:03d}.novo.png'
            try:
                if path.suffix.lower() == '.png':
                    from .png_pixels import read_png
                    read_png(path)  # validar antes de copiar
                    shutil.copy2(path, temp)
                else:
                    try:
                        from PIL import Image
                    except ImportError as exc:
                        raise ModError('Importar JPG/WEBP/BMP/TIFF exige Pillow. Use PNG.') from exc
                    try:
                        with Image.open(path) as image:
                            if image.width * image.height > 16_777_216:
                                raise ModError('Imagem acima do limite seguro de pixels.')
                            image.load()
                            image.convert('RGBA').save(temp, format='PNG')
                    except (OSError, ValueError, Image.DecompressionBombError) as exc:
                        raise ModError(f'Imagem inválida: {exc}') from exc
                if dest.is_file():
                    backups = folder / 'backups'
                    backups.mkdir(parents=True, exist_ok=True)
                    stamp = datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_%f')
                    shutil.copy2(dest, backups / f'{cid:03d}_{stamp}.png')
                temp.replace(dest)
            finally:
                temp.unlink(missing_ok=True)
        self.metadata.setdefault('ps1_image_optimizer', asdict(ImageOptions()))
        self.arts[str(cid)] = str(dest.relative_to(self.folder)).replace('\\','/')
        self.save()

    def add_effect(self, cid: int, entry: dict):
        if cid not in self.cards:
            raise ModError('Carta não carregada')
        effect = check_effect(entry)
        self.effects.setdefault(str(cid),[]).append(effect)
        self.save()

    def remove_effect(self, cid: int, idx: int):
        self.effects[str(cid)].pop(idx)
        if not self.effects[str(cid)]:
            del self.effects[str(cid)]
        self.save()

    def simulate(self, cid: int, event: str, card_override=None, effects_override=None):
        entries = effects_override if effects_override is not None else self.effects.get(str(cid), [])
        if event == ENTRY_TYPE_EVENT or any(e['evento'] == event and e['acao'] in ENTRY_EFFECTS for e in entries):
            raise ModError('Abra o Laboratório de duelo para escolher o monstro que entra e testar os marcadores.')
        if event not in EVENTS or event == 'continuo':
            raise ModError('Para efeitos contínuos, utilize o simulador de campo')
        stats = card_override if card_override is not None else self.get(cid)
        from .mod_data import global_starting_lp
        lp = global_starting_lp(self)
        state = {'ataque':int(stats['ataque']), 'defesa':int(stats['defesa']),
                 'ataque_adversario':1800, 'defesa_adversario':1500,
                 'lp_jogador':lp,'lp_adversario':lp}
        applied = []
        for eff in entries:
            if eff['evento'] != event:
                continue
            value = int(eff['valor'])
            action, enemy = eff['acao'], eff['alvo']=='inimigo'
            if action.endswith('_atk'):
                key = 'ataque_adversario' if enemy else 'ataque'
                delta = value if action=='aumentar_atk' else -value
                state[key] = max(0, state[key] + delta)
            elif action.endswith('_def'):
                key = 'defesa_adversario' if enemy else 'defesa'
                delta = value if action=='aumentar_def' else -value
                state[key] = max(0, state[key] + delta)
            elif action in ('dano_lp','cura_lp'):
                key = 'lp_adversario' if enemy else 'lp_jogador'
                state[key] = max(0,state[key] + (value if action=='cura_lp' else -value))
            applied.append(eff)
        return state, applied

    def simulate_field(self, monsters: list[dict], effects_override: dict | None = None,
                       *, deck_types: dict | None = None, equipments: list | None = None):
        """Simula efeitos contínuos; não altera dados nem o BIN do PS1."""
        from .continuous import resolve_field
        return resolve_field(monsters, effects_override if effects_override is not None else self.effects,
                             deck_types=deck_types, equipments=equipments)

    def validate(self):
        issues = []
        for cid, edits in self.edits.items():
            try:
                if int(cid) not in self.cards:
                    raise ModError('ID fora da base')
                check_card_edit(edits)
            except ModError as exc:
                issues.append(f'Carta {cid}: {exc}')
        for cid, arr in self.effects.items():
            for i, item in enumerate(arr,1):
                try:
                    check_effect(item)
                except ModError as exc:
                    issues.append(f'Efeito {cid}/{i}: {exc}')
        for cid, arr in self.effects.items():
            for eff in arr:
                if eff.get('acao') == 'bonus_por_carta_id' and int(eff.get('carta_referencia_id',0)) not in self.cards:
                    issues.append(f'Carta {cid}: referência #{eff.get("carta_referencia_id")} ausente')
        if 'edicao_mod' in self.metadata:
            from .mod_data import normalize_rules
            try:
                normalize_rules(self.metadata['edicao_mod'], {cid: self.get(cid) for cid in self.cards})
            except (ModError, KeyError, TypeError, AttributeError) as exc:
                issues.append(f'Edição do Mod: {exc}')
        orig_fusions = self.folder/'base'/'fusoes.csv'
        if self.original_ids and not orig_fusions.exists():
            issues.append('Faltam as fusões da base. Importação incompleta!')
        if orig_fusions.exists() and self.metadata.get('base_sha256',{}).get('fusoes') != sha256(orig_fusions):
            issues.append('Arquivo de fusões originais alterado externamente!')
        orig_cards = self.folder/'base'/'cartas.csv'
        if orig_cards.exists() and self.metadata.get('base_sha256',{}).get('cartas') != sha256(orig_cards):
            issues.append('Arquivo-base de cartas alterado externamente!')
        return issues

    def export(self, *, include_ps1: bool = True):
        issues = self.validate()
        if issues:
            raise ModError('Exportação bloqueada:\n'+'\n'.join(issues[:12]))
        # Não gere BIN incompleto quando a classe/tipo inviabiliza o patch.
        incompatible=ps1_unwritable_numeric_edits(self) if include_ps1 else []
        if incompatible:
            raise ModError('Exportação PS1 bloqueada para evitar perda de '
                           'ATK/DEF ou classificação da carta.\n'
                           +'\n'.join(incompatible[:10]))
        # Não exporte dados truncados pelo campo PS1 de nove bits.
        oversized=ps1_stat_export_errors(self) if include_ps1 else []
        if oversized:
            raise ModError('Exportação PS1 bloqueada: ATK/DEF de 9 bits. '
                           'Os valores altos continuam salvos e funcionam no simulador.\n'
                           +'\n'.join(oversized[:8]))
        output = self.folder/'exportacao'
        output.mkdir(parents=True,exist_ok=True)
        changes = []
        for cid in sorted(self.cards):
            if str(cid) in self.edits:
                changes.append({'id':cid, **self.edits[str(cid)]})
        _write_json_atomic(output/'alteracoes_cartas.json', changes)
        _write_json_atomic(output/'classes_cartas.json', {
            str(cid): {'raridade': self.get(cid).get('raridade', DEFAULT_RARITY),
                       'classe': name_style(self.get(cid))[0],
                       'cor_nome': name_style(self.get(cid))[1]}
            for cid in sorted(self.cards)
        })
        _write_json_atomic(output/'novas_cartas.json', {
            'status':'CATALOGO_STUDIO_COM_EXPANSAO_PS1_723_740',
            'capacidade_ps1_experimental':740,
            'observacao':'Somente Gerar jogo BIN/CUE aplica as tabelas expandidas no perfil Drop x15.',
            'cartas':{str(cid): self.get(cid) for cid, card in self.cards.items()
                      if cid > CARD_COUNT or card.get('virtual')}})
        from .richtext import native_text_only
        from .expanded import resolve_references
        textual={}
        catalog = {cid:self.get(cid) for cid in sorted(self.cards)}
        for cid, card in catalog.items():
            desc=card.get('descricao','')
            if desc:
                compiled, warnings=native_text_only(desc)
                textual[str(cid)]={'descricao_resolvida':resolve_references(compiled,catalog),
                                   'avisos':warnings}
        _write_json_atomic(output/'textos_e_codigos.json',{'status':'METADADOS_SEM_PATCH_BIN', 'cartas':textual})
        _write_json_atomic(output/'efeitos_planejados.json',
                           {'status':'SIMULACAO_APENAS_SEM_PATCH_PS1', 'efeitos_por_carta':self.effects})
        _write_json_atomic(output/'artes_referencia.json',
                           {'status':'REFERENCIA_VISUAL_APENAS_SEM_PATCH_PS1', 'artes':self.arts})
        manifest = {'projeto':self.metadata['nome'], 'gerado':_timestamp(),
                    'fusoes':'ORIGINAIS_PRESERVADAS', 'cartas_editadas':len(changes),
                    'efeitos_planejados':sum(map(len,self.effects.values())),
                    'alerta':'Exportar alterações cria arquivos JSON; não modifica o jogo. Para gravar descrições compatíveis no PS1, use Gerar jogo BIN/CUE e confira o resultado.',
                    'patch_jogavel':False, 'arquivos': ['alteracoes_cartas.json','novas_cartas.json','classes_cartas.json','textos_e_codigos.json','efeitos_planejados.json','artes_referencia.json'],
                    'cartas_virtuais':len(self.new_cards),
                    'tipo_god_status':'EDITOR_ONLY'}
        if 'edicao_mod' in self.metadata:
            _write_json_atomic(output/'edicao_mod.json', self.metadata['edicao_mod'])
            manifest['arquivos'].append('edicao_mod.json')
        source = self.folder/'base'/'source_SLUS_014.11'
        if include_ps1 and source.exists() and any(row['id'] <= CARD_COUNT and any(k in NUMERIC for k in row) for row in changes):
            data = bytearray(source.read_bytes())
            if hashlib.sha256(data).hexdigest() != self.metadata.get('base_sha256',{}).get('slus'):
                raise ModError('Executável original diverge do hash salvo; exportação bloqueada')
            byte_diffs = []
            supreme_prepared = []
            for row in changes:
                cid = row['id']
                if cid > CARD_COUNT or not (set(row) & set(NUMERIC)):
                    continue
                base = self.cards[cid]
                off = STATS_ADDR - EXE_DELTA + (cid - 1) * 4
                before = struct.unpack_from('<I', data, off)[0]
                if f'{before:08X}' != base['valor_hex'].upper():
                    raise ModError(f'Proteção: bytes originais inesperados na carta #{cid}')
                current = self.get(cid)
                stars = [int(current[key]) for key in GUARDIAN_FIELDS]
                if SUPREME in stars:
                    supreme_prepared.append(cid)
                star_1, star_2 = map(encode_ps1_star, stars)
                raw = (before & 0x80000000) | \
                      ((int(current['tipo_id']) & 31) << 26) | \
                      ((star_1 & 15) << 22) | \
                      ((star_2 & 15) << 18) | \
                      (((int(current['defesa']) // 10) & 511) << 9) | \
                      ((int(current['ataque']) // 10) & 511)
                if raw != before:
                    struct.pack_into('<I', data, off, raw)
                    byte_diffs.append({'carta_id':cid, 'offset':f'0x{off:X}',
                                       'antes':struct.pack('<I',before).hex(),
                                       'depois':struct.pack('<I',raw).hex()})
                level_off = LEVEL_ADDR - EXE_DELTA + cid
                old = data[level_off]
                new = (int(current['atributo_id'])<<4) | int(current['nivel'])
                if old != new:
                    data[level_off] = new
                    byte_diffs.append({'carta_id':cid, 'offset':f'0x{level_off:X}',
                                       'antes':f'{old:02x}', 'depois':f'{new:02x}'})
            build = output/'build_local'
            build.mkdir(exist_ok=True)
            (build/'SLUS_014.11').write_bytes(data)
            _write_json_atomic(output/'mudancas_binarias.json',byte_diffs)
            manifest['arquivos'].extend(['build_local/SLUS_014.11','mudancas_binarias.json'])
            manifest['slus_modificado_sha256'] = hashlib.sha256(data).hexdigest()
            if ps1_supports_god24(self) and any(cid <= CARD_COUNT for cid in ps1_god24_card_ids(self)):
                manifest['tipo_god_status'] = 'TIPO_24_GRAVADO_NO_SLUS_AUXILIAR'
            if supreme_prepared:
                manifest['supreme_ps1'] = {'status': 'requer_gerar_bin_cue', 'ids': supreme_prepared}
            manifest['observacao_executavel'] = ('Executável auxiliar modificado localmente; NÃO é imagem BIN/CUE '
                'jogável e não deve ser distribuído. Ainda faltam empacotamento do disco e testes in-game.')
        _write_json_atomic(output/'manifesto.json',manifest)
        return output, manifest
