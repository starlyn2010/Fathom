import re


# Only these names may appear in an expression. Everything else is rejected
# before SymPy sees it: parse_expr() runs eval() internally, so names like
# __import__ or open are real code execution, not a math error.
_SAFE_NAMES = {
    "sin", "cos", "tan", "asin", "acos", "atan",
    "sinh", "cosh", "tanh", "asinh", "acosh", "atanh",
    "log", "ln", "log10", "exp", "sqrt", "abs", "Abs",
    "factorial", "binomial", "gcd", "lcm", "Mod", "Min", "Max",
    "diff", "Derivative", "Eq", "solve",
    "simplify", "expand", "factor",
    "pi", "E", "I", "oo", "nan",
}
_SAFE_SYMPY_GLOBALS = {
    "Symbol", "Integer", "Float", "Rational", "Add", "Mul", "Pow",
    *_SAFE_NAMES,
}
_SAFE_CHARS = re.compile(r"^[0-9A-Za-z_+\-*/^%().,=\s]+$")
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_NUMBER_DOT = re.compile(r"\d+\.\d*|\.\d+")


class MathEngine:
    def _get_sympy(self):
        try:
            import sympy
            from sympy.parsing.sympy_parser import parse_expr, standard_transformations, implicit_multiplication_application
            return sympy, parse_expr, standard_transformations, implicit_multiplication_application
        except ImportError:
            return None, None, None, None
    def process(self, request: str, health_check: bool = False) -> dict:
        """Contrato unificado: Resuelve problemas usando SymPy (Lazy Load)."""
        if health_check:
            sympy, _, _, _ = self._get_sympy()
            return {"status": "success" if sympy else "error", "message": "MathEngine ready."}

        sympy, parse_expr, standard_transformations, implicit_multiplication_application = self._get_sympy()
        if not sympy:
            return {
                "status": "error",
                "message": "SymPy no instalado.",
                "instructions_for_llm": "Resuelve matemáticamente usando tu propio razonamiento."
            }


        try:
            expression_str = self._safe_expression(request)
        except ValueError as exc:
            return {"status": "error", "message": str(exc)}
        try:
            transformations = (standard_transformations + (implicit_multiplication_application,))
            safe_globals = self._safe_globals(sympy)
            steps = []
            solution = None

            if "x" in expression_str and "=" in expression_str:
                parts = expression_str.split("=")
                lhs = parse_expr(parts[0], global_dict=safe_globals, transformations=transformations)
                rhs = parse_expr(parts[1], global_dict=safe_globals, transformations=transformations)
                eq = sympy.Eq(lhs, rhs)
                sol = sympy.solve(eq)
                solution = str(sol)
                steps.append(f"1. Ecuación: {lhs} = {rhs}")
                steps.append(f"2. Solución: {solution}")
            else:
                expr = parse_expr(
                    expression_str,
                    global_dict=safe_globals,
                    transformations=transformations,
                )
                sol = sympy.simplify(expr)
                if sol.is_Rational:
                    solution = str(sol)
                elif sol.is_real:
                    solution = str(sympy.N(sol, 10))
                else:
                    solution = str(sol)
                steps.append(f"1. Evaluar: {expr}")
                steps.append(f"2. Resultado: {solution}")

            return {
                "status": "success",
                "detected_expression": expression_str,
                "solution": solution,
                "steps": steps,
                "instructions_for_llm": f"La solución a {expression_str} es {solution}."
            }
        except Exception as e:
            return {"status": "error", "message": str(e)}

    def _extract_expression(self, text: str) -> str:
        text = str(text or "").lower()
        for phrase in (
            "cuánto es", "cuanto es", "cuanto vale", "calcula", "calcular",
            "resuelve", "resolver", "¿", "?",
        ):
            text = text.replace(phrase, "")
        return text.strip()

    def _safe_expression(self, text: str) -> str:
        """Reject anything that is not plain math before SymPy evaluates it."""
        expression = self._extract_expression(text)
        if not expression:
            raise ValueError("Expresión vacía.")
        if len(expression) > 200:
            raise ValueError("Expresión demasiado larga.")
        if not _SAFE_CHARS.fullmatch(expression):
            raise ValueError("La expresión contiene caracteres no permitidos.")
        if "." in _NUMBER_DOT.sub("", expression):
            raise ValueError("La expresión contiene acceso a atributos no permitido.")
        if expression.count("=") > 1:
            raise ValueError("Solo se permite una igualdad.")
        for name in _IDENTIFIER.findall(expression):
            if name in _SAFE_NAMES:
                continue
            if len(name) == 1:
                continue
            raise ValueError(f"Nombre no permitido en la expresión: {name}")

        # Small machines must not freeze on a deliberate computation bomb.
        if re.search(r"(?:\*\*|\^)\s*\(?\s*\d{5,}", expression):
            raise ValueError("Exponente demasiado grande.")
        if re.search(r"\*\*\s*\([^)]*\*\*|\*\*\s*[A-Za-z0-9_]+\s*\*\*", expression):
            raise ValueError("Exponentes anidados no permitidos.")
        factorial = re.search(r"factorial\s*\(\s*(\d+)", expression)
        if factorial and int(factorial.group(1)) > 1000:
            raise ValueError("Factorial demasiado grande.")
        if re.search(r"\d{4,}\s*!", expression):
            raise ValueError("Factorial demasiado grande.")
        return expression

    @staticmethod
    def _safe_globals(sympy) -> dict:
        safe = {
            name: getattr(sympy, name)
            for name in _SAFE_SYMPY_GLOBALS
            if hasattr(sympy, name)
        }
        safe["__builtins__"] = {}
        return safe
