from sqlglot import parse_one, parse, exp
from sqlglot.optimizer.simplify import catch

from mdtpdb.core.session.sql_session import *
from mdtpdb.catalog.duckdb_repository import *

class SQLGateException(Exception):
    pass

class SQLGate:

    def __init__(self, session:SQLSession):
        self.dialect = "duckdb"
        self.session = session

    def get_first_ast(self, sql):
        try:
            expressions = parse(sql, read=self.dialect)
            if len(expressions) > 1:
                raise SQLGateException("Scripts not supported yet.")
            return expressions[0]
        except Exception as e:
            raise SQLGateException(f"Parsing error: {e}") from e

    def transform(self, expression):
        if isinstance(expression, exp.Select):
            md = Metadata.get()
            for table in expression.find_all(exp.Table):

                #while parsing duckdb dialect db stores in catalog and schema in db
                db = table.catalog if table.catalog != "" else self.session.current_db
                catalog = table.db if table.db != "" else self.session.default_catalog
                name = table.name

                #find table in catalog
                md_db = md.databases.get(db)
                md_table = md.get_table(db, catalog, name)

                if md_table is None:
                    raise SQLGateException("Table not exists")

                location = md_db.location + "/" + catalog + "/" + name

                replacement = "read_" + md_table.format + "('" + location + "')"

                table.set("db", None)
                table.set("catalog", None)
                table.set("this", replacement)

                return expression.sql()
        else:
            raise SQLGateException("not implemented")
