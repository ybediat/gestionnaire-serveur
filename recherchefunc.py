import ast
import os
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog


def iter_python_asts(directory):
    """Yield `(file_path, tree)` for each parsable Python file in `directory`."""
    for root, _, files in os.walk(directory):
        for file in files:
            if not file.endswith(".py"):
                continue

            file_path = os.path.join(root, file)
            try:
                with open(file_path, "r", encoding="utf-8") as f:
                    content = f.read()
            except UnicodeDecodeError:
                with open(file_path, "r", encoding="latin-1") as f:
                    content = f.read()

            try:
                tree = ast.parse(content, filename=file_path)
            except SyntaxError as exc:
                print(f"Analyse ignorée pour {file_path} (syntaxe invalide: ligne {exc.lineno}).")
                continue

            yield file_path, tree


def find_function_definitions(directory, function_name):
    """
    Recherche les définitions d'une fonction dans tous les fichiers Python.

    Utilise `ast` pour gérer correctement :
    - les signatures multi-lignes
    - les méthodes de classe
    - les `async def`
    """

    class DefinitionVisitor(ast.NodeVisitor):
        def __init__(self):
            self.class_stack = []
            self.matches = []

        def visit_ClassDef(self, node):
            self.class_stack.append(node.name)
            self.generic_visit(node)
            self.class_stack.pop()

        def visit_FunctionDef(self, node):
            if node.name == function_name:
                qualified_name = ".".join(self.class_stack + [node.name]) if self.class_stack else node.name
                self.matches.append((qualified_name, node.lineno))
            self.generic_visit(node)

        def visit_AsyncFunctionDef(self, node):
            if node.name == function_name:
                qualified_name = ".".join(self.class_stack + [node.name]) if self.class_stack else node.name
                self.matches.append((qualified_name, node.lineno))
            self.generic_visit(node)

    definitions = []

    for file_path, tree in iter_python_asts(directory):
        visitor = DefinitionVisitor()
        visitor.visit(tree)

        if visitor.matches:
            definitions.append((file_path, visitor.matches))

    if not definitions:
        print(f"Aucune définition trouvée pour '{function_name}'.")
        return []

    for file_path, matches in definitions:
        print(f"Définitions trouvées dans {file_path}:")
        for qualified_name, lineno in matches:
            print(f"  - {qualified_name} (ligne {lineno})")

    return definitions


def find_function_calls(directory, function_name):
    """
    Recherche les appels d'une fonction dans tous les fichiers Python.

    Utilise `ast` pour gérer correctement :
    - les appels multi-lignes
    - les appels directs `fonction()`
    - les appels d'attribut `objet.fonction()`
    - l'exclusion des commentaires et chaînes
    """

    class CallVisitor(ast.NodeVisitor):
        def __init__(self):
            self.scope_stack = []
            self.matches = []

        def visit_ClassDef(self, node):
            self.scope_stack.append(node.name)
            self.generic_visit(node)
            self.scope_stack.pop()

        def visit_FunctionDef(self, node):
            self.scope_stack.append(node.name)
            self.generic_visit(node)
            self.scope_stack.pop()

        def visit_AsyncFunctionDef(self, node):
            self.scope_stack.append(node.name)
            self.generic_visit(node)
            self.scope_stack.pop()

        def visit_Call(self, node):
            call_repr = None
            call_kind = None

            if isinstance(node.func, ast.Name) and node.func.id == function_name:
                call_kind = "direct"
                call_repr = node.func.id
            elif isinstance(node.func, ast.Attribute) and node.func.attr == function_name:
                call_kind = "attribut"
                try:
                    owner = ast.unparse(node.func.value)
                except Exception:
                    owner = "<expression>"
                call_repr = f"{owner}.{node.func.attr}"

            if call_kind:
                scope = ".".join(self.scope_stack) if self.scope_stack else "<module>"
                self.matches.append((call_repr, call_kind, scope, node.lineno))

            self.generic_visit(node)

    calls = []

    for file_path, tree in iter_python_asts(directory):
        visitor = CallVisitor()
        visitor.visit(tree)

        if visitor.matches:
            calls.append((file_path, visitor.matches))

    if not calls:
        print(f"Aucun appel trouvé pour '{function_name}'.")
        return []

    for file_path, matches in calls:
        print(f"Appels trouvés dans {file_path}:")
        for call_repr, call_kind, scope, lineno in matches:
            print(f"  - {call_repr} ({call_kind}, portée {scope}, ligne {lineno})")

    return calls


def find_missing_imports(directory, function_name):
    """
    Recherche les fichiers qui appellent une fonction sans import explicite.

    L'analyse se base sur `ast` pour éviter les faux positifs dans les
    commentaires, les chaînes, les appels de méthode (`objet.func()`) et les
    imports multi-lignes.
    """

    missing_imports = []

    for file_path, tree in iter_python_asts(directory):
        bound_names = set()
        bare_calls = []

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    bound_names.add(alias.asname or alias.name.split(".")[0])
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    bound_names.add(alias.asname or alias.name)
            elif isinstance(node, ast.ClassDef):
                bound_names.add(node.name)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                bound_names.add(node.name)
                for arg in node.args.posonlyargs + node.args.args + node.args.kwonlyargs:
                    bound_names.add(arg.arg)
                if node.args.vararg:
                    bound_names.add(node.args.vararg.arg)
                if node.args.kwarg:
                    bound_names.add(node.args.kwarg.arg)
            elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                bound_names.add(node.id)
            elif isinstance(node, ast.ExceptHandler) and node.name:
                bound_names.add(node.name)
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                if node.func.id == function_name:
                    bare_calls.append(node.lineno)

        if bare_calls and function_name not in bound_names:
            missing_imports.append((file_path, bare_calls))

    if not missing_imports:
        print(f"Aucune importation manquante détectée pour '{function_name}'.")
        return []

    for file_path, line_numbers in missing_imports:
        lines = ", ".join(str(line) for line in line_numbers)
        print(
            f"Importation potentiellement manquante pour la fonction "
            f"'{function_name}' dans {file_path} (lignes: {lines})"
        )

    return missing_imports


def find_class_definitions(directory, class_name):
    """Recherche les définitions d'une classe dans tous les fichiers Python."""

    class ClassDefinitionVisitor(ast.NodeVisitor):
        def __init__(self):
            self.class_stack = []
            self.matches = []

        def visit_ClassDef(self, node):
            qualified_name = ".".join(self.class_stack + [node.name]) if self.class_stack else node.name
            if node.name == class_name:
                self.matches.append((qualified_name, node.lineno))

            self.class_stack.append(node.name)
            self.generic_visit(node)
            self.class_stack.pop()

    definitions = []

    for file_path, tree in iter_python_asts(directory):
        visitor = ClassDefinitionVisitor()
        visitor.visit(tree)

        if visitor.matches:
            definitions.append((file_path, visitor.matches))

    if not definitions:
        print(f"Aucune définition de classe trouvée pour '{class_name}'.")
        return []

    for file_path, matches in definitions:
        print(f"Définitions de classe trouvées dans {file_path}:")
        for qualified_name, lineno in matches:
            print(f"  - {qualified_name} (ligne {lineno})")

    return definitions


def find_class_usages(directory, class_name):
    """
    Recherche les usages simples d'une classe dans tous les fichiers Python.

    Détecte :
    - les instanciations `MaClasse()`
    - les instanciations via attribut `module.MaClasse()`
    - l'héritage `class Enfant(MaClasse)`
    - les imports `from xxx import MaClasse`
    """

    class ClassUsageVisitor(ast.NodeVisitor):
        def __init__(self):
            self.scope_stack = []
            self.matches = []

        def _scope(self):
            return ".".join(self.scope_stack) if self.scope_stack else "<module>"

        def visit_ClassDef(self, node):
            for base in node.bases:
                base_repr = None

                if isinstance(base, ast.Name) and base.id == class_name:
                    base_repr = base.id
                elif isinstance(base, ast.Attribute) and base.attr == class_name:
                    try:
                        owner = ast.unparse(base.value)
                    except Exception:
                        owner = "<expression>"
                    base_repr = f"{owner}.{base.attr}"

                if base_repr:
                    self.matches.append((base_repr, "heritage", self._scope(), node.lineno))

            self.scope_stack.append(node.name)
            self.generic_visit(node)
            self.scope_stack.pop()

        def visit_FunctionDef(self, node):
            self.scope_stack.append(node.name)
            self.generic_visit(node)
            self.scope_stack.pop()

        def visit_AsyncFunctionDef(self, node):
            self.scope_stack.append(node.name)
            self.generic_visit(node)
            self.scope_stack.pop()

        def visit_Call(self, node):
            usage_repr = None
            usage_kind = None

            if isinstance(node.func, ast.Name) and node.func.id == class_name:
                usage_kind = "instanciation"
                usage_repr = node.func.id
            elif isinstance(node.func, ast.Attribute) and node.func.attr == class_name:
                usage_kind = "instanciation-attribut"
                try:
                    owner = ast.unparse(node.func.value)
                except Exception:
                    owner = "<expression>"
                usage_repr = f"{owner}.{node.func.attr}"

            if usage_kind:
                self.matches.append((usage_repr, usage_kind, self._scope(), node.lineno))

            self.generic_visit(node)

        def visit_ImportFrom(self, node):
            for alias in node.names:
                if alias.name == class_name or alias.asname == class_name:
                    module = node.module or "."
                    import_repr = f"from {module} import {alias.name}"
                    if alias.asname:
                        import_repr += f" as {alias.asname}"
                    self.matches.append((import_repr, "import-from", self._scope(), node.lineno))

            self.generic_visit(node)

    usages = []

    for file_path, tree in iter_python_asts(directory):
        visitor = ClassUsageVisitor()
        visitor.visit(tree)

        if visitor.matches:
            usages.append((file_path, visitor.matches))

    if not usages:
        print(f"Aucun usage simple trouvé pour la classe '{class_name}'.")
        return []

    for file_path, matches in usages:
        print(f"Usages de la classe trouvés dans {file_path}:")
        for usage_repr, usage_kind, scope, lineno in matches:
            print(f"  - {usage_repr} ({usage_kind}, portée {scope}, ligne {lineno})")

    return usages


def select_directory():
    """Ouvre une boîte de dialogue pour sélectionner un dossier."""
    root = tk.Tk()
    root.withdraw()
    directory = filedialog.askdirectory(title="Sélectionnez un dossier")
    root.destroy()
    return directory


def get_search_name(search_type):
    """Ouvre une boîte de dialogue pour entrer le nom à rechercher."""
    root = tk.Tk()
    root.withdraw()
    search_name = simpledialog.askstring(
        f"Nom de la {search_type}",
        f"Entrez le nom de la {search_type} à rechercher:"
    )
    root.destroy()
    return search_name


def get_search_type():
    """Demande s'il faut rechercher une fonction ou une classe."""
    root = tk.Tk()
    root.withdraw()
    search_class = messagebox.askyesno(
        "Type de recherche",
        "Voulez-vous rechercher une classe ?\n\nOui = classe\nNon = fonction"
    )
    root.destroy()
    return "classe" if search_class else "fonction"


if __name__ == "__main__":
    directory = select_directory()
    if directory:
        search_type = get_search_type()
        search_name = get_search_name(search_type)
        if search_name:
            if search_type == "fonction":
                print(f"\nRecherche des définitions de la fonction '{search_name}'...")
                find_function_definitions(directory, search_name)
                print(f"\nRecherche des appels de la fonction '{search_name}'...")
                find_function_calls(directory, search_name)
                print(f"\nRecherche des importations manquantes pour la fonction '{search_name}'...")
                find_missing_imports(directory, search_name)
            else:
                print(f"\nRecherche des définitions de la classe '{search_name}'...")
                find_class_definitions(directory, search_name)
                print(f"\nRecherche des usages de la classe '{search_name}'...")
                find_class_usages(directory, search_name)
        else:
            print(f"Aucun nom de {search_type} fourni.")
    else:
        print("Aucun dossier sélectionné.")
