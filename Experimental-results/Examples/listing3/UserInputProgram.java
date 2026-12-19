import java.util.Scanner;

public class UserInputProgram {
    public static void main(String[] args) {
        Scanner scanner = new Scanner(System.in);
        System.out.print("Enter a number: ");
        int x = scanner.nextInt();
        if (x <= 0) {
            int error = -1;
            System.out.println("error = " + error);
        } else {
            int sum = 0;
            int n = 0;
            while (sum < x) {
                n = n + 1;
                sum = sum + (n * n * n);
            }
            System.out.println("n = " + n);
        }
    }
}
