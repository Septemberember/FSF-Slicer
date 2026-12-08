public class ScoreCalculator {

    public static int calculateBonus(int baseScore) {
        int bracket = 0;
        int multiplier = 0;
        if (baseScore < 5) {
            baseScore = 5;
            multiplier = multiplier - 3;
        }
        int bonus = baseScore * 2 - 15;
        if (bonus >= 13 && bonus <= 21) {
        } else {
            bracket = bonus % 5;
            bonus = bracket + multiplier * 5;
        }
        return bonus;
    }
}
