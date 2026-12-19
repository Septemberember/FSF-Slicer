public class Calculator {
    public static int calculate(int num1, int num2, char operator) {
        int result;
        if (operator == '+') {
            result = num1 + num2;
        } else if (operator == '-') {
            result = num1 - num2;
        } else if (operator == '*') {
            result = num1 * num2;
        } else if (operator == '/' && num2 != 0) {
            result = num1 / num2;
        } else if (operator == '/' && num2 == 0) {
            throw new ArithmeticException("Division by zero");
        } else if (operator == '%' && num2 != 0) {
            result = num1 % num2;
        } else if (operator == '%' && num2 == 0) {
            throw new ArithmeticException("Modulo by zero");
        } else {
            throw new IllegalArgumentException("Unsupported operator");
        }
        return result;
    }
}
