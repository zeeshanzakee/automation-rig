"""Deterministic, explicitly selected context for native coding.

No inference of authority: a canonical story may select top-level Python
symbols, or an append-only source inventory. Unselected files stay complete.
"""
from __future__ import annotations

import ast
from collections.abc import Mapping


def _class_interface(node: ast.ClassDef) -> str:
    """Keep class API and declarative fields. Do not send method implementations."""
    for member in node.body:
        if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
            docs = member.body[:1] if ast.get_docstring(member, clean=False) is not None else []
            member.body = docs + [ast.Expr(value=ast.Constant(value=...))]
        elif isinstance(member, ast.ClassDef):
            _class_interface(member)
        elif isinstance(member, (ast.Assign, ast.AnnAssign, ast.Pass, ast.Import, ast.ImportFrom)):
            # Dataclass fields, class attributes and aliases are contracts.
            # Refuse executable function bodies masquerading as fields.
            if any(isinstance(item,ast.Lambda) for item in ast.walk(member)):
                raise ValueError("coding_context_dynamic_class_interface")
        elif not (isinstance(member,ast.Expr) and isinstance(member.value,ast.Constant)
                  and isinstance(member.value.value,str)):
            raise ValueError("coding_context_dynamic_class_interface")
    return ast.unparse(node)


def project_python(source: str, selection: Mapping) -> dict:
    if (not isinstance(selection, Mapping) or set(selection) != {'mode','symbols'}
            or selection['mode'] not in {'symbols','append_only','interfaces'}
            or not isinstance(selection['symbols'],list)
            or any(not isinstance(x,str) or not x.isidentifier() for x in selection['symbols'])
            or len(set(selection['symbols'])) != len(selection['symbols'])):
        raise ValueError('coding_context_selection_invalid')
    tree=ast.parse(source)
    lines=source.splitlines(keepends=True)
    definitions={}
    for node in tree.body:
        if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef)):
            definitions.setdefault(node.name,[]).append(node)
    chosen=set(selection['symbols'])
    if any(len(definitions.get(name,[]))!=1 for name in chosen):
        raise ValueError('coding_context_symbol_missing_or_ambiguous')
    if selection['mode'] in {'symbols','interfaces'} and not chosen:
        raise ValueError('coding_context_symbols_required')
    if selection['mode']=='interfaces':
        # Read-only contracts include constructors and method signatures.
        # The parsed module is per-call and is never imported or executed.
        interfaces=[]
        for name in sorted(chosen):
            node=definitions[name][0]
            if isinstance(node,ast.ClassDef):
                interfaces.append({'symbol':name,'class_definition':_class_interface(node)})
            else:
                prefix='async def ' if isinstance(node,ast.AsyncFunctionDef) else 'def '
                signature=prefix+name+'('+ast.unparse(node.args)+')'
                if node.returns is not None:signature+=' -> '+ast.unparse(node.returns)
                interfaces.append({'symbol':name,'signature':signature+':',
                                   'decorators':[ast.unparse(d) for d in node.decorator_list],
                                   'docstring':ast.get_docstring(node,clean=False)})
        return {'mode':'interfaces','imports':[ast.unparse(n) for n in tree.body if isinstance(n,(ast.Import,ast.ImportFrom))],
                'interfaces':interfaces,'implementation_bodies_omitted':True}
    # Include every module-level statement other than unselected definitions,
    # and recursively include referenced local definitions. Conservative by
    # design: never use lexical similarity to guess which body is relevant.
    base=[node for node in tree.body if not isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef))]
    nodes=list(base)
    seen=set()
    if selection['mode']=='symbols':
        chosen.update(n.id for node in base for n in ast.walk(node) if isinstance(n,ast.Name) and n.id in definitions)
    while chosen-seen:
        name=sorted(chosen-seen)[0];seen.add(name)
        if len(definitions.get(name,[]))!=1:raise ValueError('coding_context_symbol_missing_or_ambiguous')
        node=definitions[name][0];nodes.append(node)
        chosen.update(n.id for n in ast.walk(node) if isinstance(n,ast.Name) and n.id in definitions)
    if selection['mode']=='append_only':
        # Explicitly name any existing fixtures/helper bodies required for new
        # tests. Full previous tests are preserved verbatim by append semantics.
        nodes=[node for node in nodes if not isinstance(node,ast.Expr) or not isinstance(node.value,ast.Constant) or not isinstance(node.value.value,str)]
    spans=[]
    for node in sorted(nodes,key=lambda n:n.lineno):
        start=min([node.lineno,*[d.lineno for d in getattr(node,'decorator_list',[])]])
        end=node.end_lineno
        # AST columns are not used: exact full source lines (including
        # decorators) are needed for anchored edits, not generated signatures.
        spans.append({'start_line':start,'end_line':end,'text':''.join(lines[start-1:end])})
    return {'mode':selection['mode'],'spans':spans,'definitions':sorted(definitions),
            'included_symbols':sorted(seen),'omitted_symbols':sorted(set(definitions)-seen)}
