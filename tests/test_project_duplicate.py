"""Duplicar projeto: cópia completa com outro nome e caminhos internos atualizados."""
import json
import tempfile
import unittest
from pathlib import Path

from fmstudio.core import ModError, Project


class DuplicateProjectTests(unittest.TestCase):
    def test_copy_keeps_work_and_moves_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = Project.create(root / 'Original', 'Meu MOD')
            (project.folder / 'base').mkdir()
            (project.folder / 'base' / 'extra.txt').write_text('base', encoding='utf-8')
            (project.folder / 'exportacao').mkdir()
            (project.folder / 'exportacao' / 'jogo.bin').write_bytes(b'x' * 10)
            project.effects = {'5': [{'evento': 'invocar', 'acao': 'dano_lp', 'alvo': 'inimigo', 'valor': 300}]}
            project.metadata['deep_extraction'] = {'results_path': str(project.folder / 'base' / 'extracao')}
            project.metadata['base_source'] = str(root / 'jogo_original.bin')
            project.save()

            copy = project.duplicate(root / 'Copia', 'Meu MOD 2')
            self.assertEqual(copy.metadata['nome'], 'Meu MOD 2')
            self.assertEqual(copy.effects, project.effects)
            self.assertTrue((copy.folder / 'base' / 'extra.txt').is_file())
            self.assertFalse((copy.folder / 'exportacao').exists())
            self.assertFalse((copy.folder / 'backups').exists())
            self.assertEqual(Path(copy.metadata['deep_extraction']['results_path']),
                             (root / 'Copia').resolve() / 'base' / 'extracao')
            self.assertEqual(copy.metadata['base_source'], str(root / 'jogo_original.bin'))
            self.assertEqual(copy.metadata['copiado_de']['nome'], 'Meu MOD')
            # o original continua intacto
            original = json.loads((project.folder / 'projeto.json').read_text(encoding='utf-8'))
            self.assertEqual(original['nome'], 'Meu MOD')

    def test_refuses_busy_or_inner_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = Project.create(root / 'Original', 'Meu MOD')
            (root / 'Ocupada').mkdir()
            (root / 'Ocupada' / 'a.txt').write_text('x', encoding='utf-8')
            for folder in (root / 'Ocupada', project.folder / 'dentro', project.folder):
                with self.assertRaises(ModError):
                    project.duplicate(folder, 'Copia')
            with self.assertRaises(ModError):
                project.duplicate(root / 'Nova', '  ')


if __name__ == '__main__':
    unittest.main()
