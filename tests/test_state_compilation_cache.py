"""Pure compilation reuse must never reuse bindings, metadata or mutable ASTs."""
from concurrent.futures import ThreadPoolExecutor
from inspect import signature

import pytest
from sqlglot import ErrorLevel, exp, parse_one

from harness.persistence import dialect


@pytest.fixture(autouse=True)
def clear_templates():
    dialect._ast_template.cache_clear()
    dialect._token_template.cache_clear()
    yield
    dialect._ast_template.cache_clear()
    dialect._token_template.cache_clear()


def test_cached_templates_never_receive_bound_values_or_column_metadata(monkeypatch):
    parsed=[]
    original=dialect.parse_one
    def observe(statement,**kwargs):
        parsed.append(statement)
        return original(statement,**kwargs)
    monkeypatch.setattr(dialect,'parse_one',observe)
    query="SELECT ?, ?, '? % :not_a_bind' AS literal WHERE 1"
    first=dialect.compile_statement(query,('private-actor-a','private-workspace-a'))
    second=dialect.compile_statement(query,('private-actor-b','private-workspace-b'))
    assert first[0]==second[0] and first[1] is not second[1]
    assert first[1]=={'__state_p0':'private-actor-a','__state_p1':'private-workspace-a'}
    assert second[1]=={'__state_p0':'private-actor-b','__state_p1':'private-workspace-b'}
    assert len(parsed)==1 and all('private-' not in sql for sql in parsed)
    assert list(signature(dialect._ast_template).parameters)==['statement','read','error_level']
    assert list(signature(dialect._token_template).parameters)==['dialect','statement']


def test_each_insert_rereads_changed_column_metadata_and_identity():
    columns=[('workspace','text',True,None,'','',True),
        ('name','text',True,None,'','',True),('content','text',False,None,'','',False),
        ('rowid','bigint',True,None,'','d',False)]
    different=[(a,b,c,d,e,f,a=='name') for a,b,c,d,e,f,g in columns if a!='rowid']
    calls=[]
    def metadata(rows):
        def read(table):calls.append(table);return rows
        return read
    query='INSERT OR REPLACE INTO notes(workspace,name,content) VALUES(?,?,?)'
    one=dialect.compile_statement(query,('a','key','one'),columns=metadata(columns))
    two=dialect.compile_statement(query,('b','key','two'),columns=metadata(different))
    assert calls==['notes','notes']
    assert 'ON CONFLICT("workspace", "name")' in one[0]
    assert 'ON CONFLICT("name")' in two[0]
    # Explicit rowid compatibility remains calculated on this call's metadata.
    assert one[2] and not two[2]
    assert one[1]['__state_p2']=='one' and two[1]['__state_p2']=='two'
    assert dialect._ast_template.cache_info().hits>=1


def test_ast_and_token_comments_are_owned_by_each_compilation():
    first=dialect._parse_one('SELECT 1',read='sqlite',error_level=ErrorLevel.RAISE)
    first.expressions[0].set('this','999')
    other=dialect._parse_one('SELECT 1',read='sqlite',error_level=ErrorLevel.RAISE)
    assert other.expressions[0].this=='1'
    tokens=dialect._tokens('sqlite','SELECT 1 /* original */')
    tokens[0].text='MODIFIED'
    annotated=next(token for token in tokens if token.comments)
    annotated.comments.append('private appended mutation')
    fresh=dialect._tokens('sqlite','SELECT 1 /* original */')
    assert fresh[0].text=='SELECT'
    assert all('private appended mutation' not in (token.comments or ()) for token in fresh)


def test_generated_identity_is_not_repeated_or_shared_across_threads():
    def compile_one(number):
        sql,bindings,hidden=dialect.compile_statement('CREATE TABLE records(id INTEGER PRIMARY KEY,body TEXT)')
        parsed=parse_one(sql,read='postgres')
        names=[column.name for column in parsed.this.expressions if isinstance(column,exp.ColumnDef)]
        assert names.count('rowid')==1
        assert names.count('id')==1 and bindings==() and hidden is False
        return sql
    with ThreadPoolExecutor(max_workers=8) as pool:
        outputs=list(pool.map(compile_one,range(64)))
    assert len(set(outputs))==1


def test_concurrent_actors_keep_their_own_values_even_with_one_template():
    def compile_one(number):
        sql,bindings,hidden=dialect.compile_statement('SELECT ? AS actor,? AS workspace',
            ('actor-'+str(number),'workspace-'+str(number)))
        assert bindings=={'__state_p0':'actor-'+str(number),'__state_p1':'workspace-'+str(number)}
        assert 'actor-'+str(number) not in sql and hidden is False
        return id(bindings)
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(compile_one,range(100)))


@pytest.mark.parametrize('query,values',[
    ("SELECT ?,':__state_p0 % ?' AS content /* ? 10% */",('value',)),
    ("SELECT :named,':named 100%' AS content /* :named */",{'named':'different'}),
    ("SELECT json_extract(?, '$.confidence'),json_extract(?, '$.healthy')",('{"confidence":0.2}','{"healthy":true}')),
    ('SELECT bm25(notes_fts) FROM notes_fts WHERE notes_fts MATCH ?',( '"company"* OR "organisation"*',)),
    ('SAVEPOINT private_step',()),('RELEASE SAVEPOINT private_step',()),
    ('ROLLBACK TO SAVEPOINT private_step',()),
    ('CREATE TEMP TABLE graph_nodes (LIKE "h_scope".graph_nodes INCLUDING ALL) ON COMMIT DROP',()),
])
def test_cached_and_uncached_compilation_remain_identical(monkeypatch,query,values):
    with monkeypatch.context() as context:
        context.setattr(dialect,'_cacheable',lambda _statement:False)
        expected=dialect.compile_statement(query,values)
    assert dialect.compile_statement(query,values)==expected
    assert dialect.compile_statement(query,values)==expected


@pytest.mark.parametrize('query,values',[
    ('SELECT ?',()),('SELECT ?',(1,2)),('SELECT ?',{'key':1}),
    ('SELECT :key',{'bad-name':1}),('SAVEPOINT scoped',(1,)),
    ('CREATE TEMP TABLE x (LIKE "h".notes INCLUDING ALL) ON COMMIT DROP; DROP TABLE notes',()),
])
def test_parameter_and_closed_sql_validation_still_runs_on_every_call(query,values):
    for _ in range(3):
        with pytest.raises(ValueError):dialect.compile_statement(query,values)


def test_caches_are_bounded_and_large_or_wide_utf8_templates_bypass_them():
    for index in range(300):
        dialect.compile_statement(f'SELECT {index} AS item')
    assert dialect._ast_template.cache_info().maxsize==256
    assert dialect._ast_template.cache_info().currsize==256
    assert dialect._token_template.cache_info().maxsize==256
    assert dialect._token_template.cache_info().currsize==256
    dialect._ast_template.cache_clear();dialect._token_template.cache_clear()
    for text in ('x'*32768,'漢'*12000):
        query="SELECT '"+text+"' AS content"
        for _ in range(2):
            sql,values,hidden=dialect.compile_statement(query)
            assert parse_one(sql,read='postgres').expressions[0].this.this==text
            assert values==() and hidden is False
    assert dialect._ast_template.cache_info().currsize==0
    assert dialect._token_template.cache_info().currsize==0
